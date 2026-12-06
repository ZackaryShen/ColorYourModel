import { invoke } from "@tauri-apps/api/core";
import { inside, isSimple, type Point } from "./referenceGeometry";
import type { SemanticReliefProposal, SemanticReliefRaster } from "./semanticReliefGeometry";
import type { RegisteredAssemblyView, SemanticCandidate } from "./semanticReference";
import type { VisionConfig, VisionReference } from "./vision";

export interface ReliefModel {
  raster: SemanticReliefRaster;
  proposals: SemanticReliefProposal[];
  refineSlot?: (proposal: SemanticReliefProposal, active: () => boolean) => Promise<number[]>;
}
interface Observation {
  name: string;
  profile: string;
  image: number;
  point: Point;
  targetPoint: Point | null;
}
interface ReliefSelection { id: number; point: Point }

const MAX_OPTIONS = 24;
const TILE = 172;
const COLUMNS = 4;

function significantCorners(proposal: SemanticReliefProposal): number {
  const corners = [...proposal.polygon];
  const [l, t, r, b] = proposal.bbox;
  const tolerance = Math.hypot(r - l, b - t) * 0.035;
  let removed = true;
  while (removed && corners.length > 3) {
    removed = false;
    for (let i = 0; i < corners.length; i++) {
      const [ax, ay] = corners[(i + corners.length - 1) % corners.length];
      const [bx, by] = corners[i];
      const [cx, cy] = corners[(i + 1) % corners.length];
      const span = Math.hypot(cx - ax, cy - ay);
      if (!span || Math.abs((cx - ax) * (ay - by) - (ax - bx) * (cy - ay)) / span <= tolerance) {
        corners.splice(i, 1);
        removed = true;
        break;
      }
    }
  }
  return corners.length;
}

function candidateDistance([x, y]: Point, [l, t, r, b]: SemanticReliefProposal["bbox"]) {
  return Math.hypot(Math.max(l - x, 0, x - r), Math.max(t - y, 0, y - b));
}

function completeWalls(proposals: readonly SemanticReliefProposal[], target: Point | null) {
  // A wall must descend below the adjacent rim and meet it obliquely.
  const surfaces = proposals.filter(({ surface }) =>
    surface && surface.rimAlignment < .75 && surface.insetFraction > .025 && surface.insetCoverage > .65);
  const faces = surfaces.map(wall => new Set(wall.faceIndices));
  const walls = surfaces.filter(wall => !surfaces.some((other, index) =>
    other.pixels > 3 * wall.pixels && wall.faceIndices.every(id => faces[index].has(id))));
  if (!target || walls.length < 2) return walls;
  const distances = walls.map(wall => candidateDistance(target, wall.bbox));
  // Localization is approximate. Compare whole walls to fragments in the same image neighborhood.
  const neighborhood = Math.min(...distances) + .12;
  const localWalls = walls.filter((_, index) => distances[index] <= neighborhood);
  const dominantArea = Math.max(...localWalls.map(wall => wall.pixels));
  return localWalls.filter(wall => wall.pixels >= dominantArea / 3);
}

function orientedAspect(points: Point[]) {
  let area = Infinity;
  let aspect = 1;
  for (let i = 0; i < points.length; i++) {
    const [x, y] = points[i], [nx, ny] = points[(i + 1) % points.length];
    const dx = nx - x, dy = ny - y;
    const length = Math.hypot(dx, dy);
    if (!length) continue;
    const ux = dx / length, uy = dy / length;
    let left = Infinity, right = -Infinity, top = Infinity, bottom = -Infinity;
    for (const [px, py] of points) {
      const u = px * ux + py * uy, v = py * ux - px * uy;
      left = Math.min(left, u);
      right = Math.max(right, u);
      top = Math.min(top, v);
      bottom = Math.max(bottom, v);
    }
    const w = right - left, h = bottom - top;
    if (w > 0 && h > 0 && w * h < area) {
      area = w * h;
      aspect = Math.max(w, h) / Math.min(w, h);
    }
  }
  return aspect;
}

function isSlotFloor({ surface, polygon }: SemanticReliefProposal) {
  return !!surface && surface.rimAlignment >= .97 && surface.insetFraction > .01 &&
    surface.insetCoverage > .65 && orientedAspect(polygon) >= 5;
}

function completeSlotFloors(proposals: readonly SemanticReliefProposal[], target: Point | null) {
  const floors = proposals.filter(isSlotFloor);
  if (floors.length < 2) return floors;
  const dominant = Math.max(...floors.map(floor => floor.pixels));
  const nearbyFloors = floors.filter(floor => floor.pixels >= dominant * .5 ||
    (target && inside(target, floor.polygon)));
  const faceSets = nearbyFloors.map(floor => new Set(floor.faceIndices));
  return nearbyFloors.filter(floor => !nearbyFloors.some((other, index) =>
    other.pixels > floor.pixels && floor.faceIndices.every(id => faceSets[index].has(id))));
}

export function rankReliefOptions(
  proposals: readonly SemanticReliefProposal[],
  profile: string,
  targetPoint: Point | null,
): SemanticReliefProposal[] {
  const floors = profile === "slot" ? completeSlotFloors(proposals, targetPoint) : [];
  const eligible = profile === "recess-wall" ? completeWalls(proposals, targetPoint)
    : profile === "slot" ? floors : proposals;
  const longestFloor = floors.length ? Math.max(...floors.map(floor => floor.pixels)) : 0;
  const ranked = eligible.map(proposal => {
    const [l, t, r, b] = proposal.bbox;
    const ratio = Math.max(r - l, b - t) / Math.max(1e-5, Math.min(r - l, b - t));
    const corners = significantCorners(proposal);
    const distance = targetPoint ? Math.hypot(targetPoint[0] - proposal.point[0], targetPoint[1] - proposal.point[1]) : 0;
    let shapePenalty = 0;
    if (profile === "triangle") shapePenalty = Math.abs(corners - 3) * .12 + Math.max(0, ratio - 2.4) * .09;
    if (profile === "slot" || profile === "strip") shapePenalty = Math.max(0, 4 - ratio) * .09;
    if (profile === "panel") shapePenalty = Math.max(0, ratio - 2.5) * .06 + (corners === 3 ? .10 : 0);
    const sizePenalty = profile === "panel" && proposal.pixels < 120 ? .08 : 0;
    const rank = longestFloor
      ? 1 - proposal.pixels / longestFloor + distance * .5
      : distance + shapePenalty + sizePenalty - proposal.angles.length * .008;
    return { proposal, rank };
  }).sort((a, b) => a.rank - b.rank || a.proposal.id - b.proposal.id);
  const selected: SemanticReliefProposal[] = [];
  for (const { proposal } of ranked) {
    if (selected.some(previous =>
      Math.hypot(previous.point[0] - proposal.point[0], previous.point[1] - proposal.point[1]) < .006 &&
      Math.abs(previous.pixels - proposal.pixels) <= .15 * Math.max(previous.pixels, proposal.pixels))) continue;
    selected.push(proposal);
    if (selected.length >= MAX_OPTIONS) break;
  }
  return selected;
}

function drawReliefAtlas(
  target: HTMLImageElement,
  { width, height, firstHit }: SemanticReliefRaster,
  options: SemanticReliefProposal[],
): string {
  const canvas = document.createElement("canvas");
  const columns = Math.min(options.length, COLUMNS);
  canvas.width = columns * TILE;
  canvas.height = Math.ceil(options.length / columns) * TILE;
  const atlas = canvas.getContext("2d");
  const buffer = document.createElement("canvas");
  const mask = buffer.getContext("2d");
  if (!atlas || !mask) throw Error("Unable to render relief candidates.");
  atlas.fillStyle = "#e8edf1";
  atlas.fillRect(0, 0, canvas.width, canvas.height);
  atlas.font = "bold 17px sans-serif";

  for (const [index, option] of options.entries()) {
    const [left, top, right, bottom] = option.bbox;
    const margin = Math.max(7, Math.round(.23 * Math.max((right - left) * width, (bottom - top) * height)));
    const x0 = Math.max(0, Math.floor(left * width) - margin);
    const y0 = Math.max(0, Math.floor(top * height) - margin);
    const w = Math.min(width, Math.ceil(right * width) + margin) - x0;
    const h = Math.min(height, Math.ceil(bottom * height) + margin) - y0;
    if (w <= 0 || h <= 0) continue;
    buffer.width = w;
    buffer.height = h;
    const overlay = mask.createImageData(w, h);
    const accepted = new Set(option.faceIndices);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      if (!accepted.has(firstHit[(y0 + y) * width + x0 + x])) continue;
      const start = (y * w + x) * 4;
      overlay.data[start] = 255;
      overlay.data[start + 1] = 121;
      overlay.data[start + 2] = 20;
      overlay.data[start + 3] = 210;
    }
    mask.putImageData(overlay, 0, 0);

    const tileX = (index % columns) * TILE, tileY = Math.floor(index / columns) * TILE;
    const scale = Math.min((TILE - 10) / w, (TILE - 36) / h);
    const dw = w * scale, dh = h * scale;
    const dx = tileX + (TILE - dw) / 2, dy = tileY + (TILE - 26 - dh) / 2;
    atlas.drawImage(target, x0 * target.width / width, y0 * target.height / height,
      w * target.width / width, h * target.height / height, dx, dy, dw, dh);
    atlas.imageSmoothingEnabled = scale < 2;
    atlas.drawImage(buffer, dx, dy, dw, dh);
    atlas.imageSmoothingEnabled = true;
    atlas.fillStyle = "#182432";
    atlas.fillText("ID " + option.id, tileX + 9, tileY + TILE - 9);
  }
  return canvas.toDataURL("image/jpeg", .93);
}

export function isOppositeAssemblyView(toward: readonly [number, number, number], source: Point) {
  const span = Math.hypot(toward[0], toward[1]);
  const sourceSpan = Math.hypot(...source);
  // Near-overhead locks have no reliable horizontal facing.
  if (span < .35 || sourceSpan < .9) return false;
  return (toward[0] * source[0] + toward[1] * source[1]) / (span * sourceSpan) < -.45;
}

interface ReliefRecognition {
  config: VisionConfig;
  references: VisionReference[];
  targetDataUrl: string;
  focus: string;
  language: string;
  viewpoints?: readonly RegisteredAssemblyView[];
  partIds: ReadonlyMap<number, number[]>;
  reliefModel: (active: () => boolean) => Promise<ReliefModel>;
}

export async function suggestSemanticReliefs(input: ReliefRecognition, active: () => boolean): Promise<SemanticCandidate[]> {
  const { config, references, targetDataUrl, focus, language } = input;
  const observed = await invoke<Observation[]>("observe_semantic_reliefs", { config, references, targetDataUrl, focus, language });
  if (!active() || !observed.length) return [];
  const model = await input.reliefModel(active);
  if (!active() || !model.proposals.length) return [];
  const target = new Image();
  target.src = targetDataUrl;
  await target.decode();
  if (!active()) return [];
  const mapped = await Promise.allSettled(observed.map(async (observation, index) => {
    const reference = references[observation.image - 1];
    if (!reference || !active()) return null;
    const sourceView = input.viewpoints?.find(item => item.image === observation.image);
    if (sourceView && model.raster.towardCamera &&
        isOppositeAssemblyView(model.raster.towardCamera, sourceView.towardCamera)) return null;
    const options = rankReliefOptions(model.proposals, observation.profile, observation.targetPoint);
    if (!options.length) return null;
    const atlasDataUrl = drawReliefAtlas(target, model.raster, options);
    const selected = await invoke<ReliefSelection | null>("choose_semantic_relief", {
      config, reference, targetDataUrl, atlasDataUrl, ids: options.map(p => p.id), observation,
    });
    if (!selected || !active()) return null;
    const match = options.find(p => p.id === selected.id);
    if (!match || (observation.profile === "slot" && !isSlotFloor(match))) return null;
    const contour = match.polygon.length >= 3 && isSimple(match.polygon) && inside(match.point, match.polygon)
      ? match.polygon : [];
    const faceIndices = observation.profile === "slot" && model.refineSlot
      ? await model.refineSlot(match, active) : match.faceIndices;
    if (!active()) return null;
    const first = match.faceIndices[0];
    const partId = [...input.partIds].find(([, faces]) => faces.includes(first))?.[0];
    return {
      id: String(index), name: observation.name, kind: "detail" as const, color: null,
      evidence: { image: observation.image, point: selected.point },
      partIds: partId === undefined ? [] : [partId],
      contour, anchor: contour.length ? match.point : null,
      faceIndices, accepted: faceIndices.length > 0,
      geometryRelief: true as const,
    };
  }));
  if (!active()) return [];
  const used = new Set<string>();
  const candidates = mapped.flatMap(result => {
    if (result.status !== "fulfilled" || !result.value) return [];
    const key = result.value.faceIndices.join(",");
    if (used.has(key)) return [];
    used.add(key);
    return [result.value];
  });
  const failure = mapped.find(result => result.status === "rejected");
  if (!candidates.length && failure?.status === "rejected") throw failure.reason;
  return candidates;
}
