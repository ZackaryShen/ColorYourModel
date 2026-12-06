import { invoke } from "@tauri-apps/api/core";
import { inside, isSimple, type Point } from "./referenceGeometry";
import type { SemanticReliefProposal, SemanticReliefRaster } from "./semanticReliefGeometry";
import { bindSemanticReliefRibGroup, type SemanticReliefRibGroup } from "./semanticReliefRibGroups";
import { findSemanticReliefRibPhotoEvidence } from "./semanticReliefRibPhoto";
import type { RegisteredAssemblyView, SemanticCandidate } from "./semanticReference";
import type { VisionConfig, VisionReference } from "./vision";

export interface ReliefModel {
  raster: SemanticReliefRaster;
  proposals: SemanticReliefProposal[];
  refineSlot?: (proposal: SemanticReliefProposal, active: () => boolean) => Promise<number[]>;
  ribGroups?: (frame: RibFrame, active: () => boolean) => Promise<SemanticReliefRibGroup[]>;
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

interface MatchedRelief {
  candidate: SemanticCandidate;
  profile: string;
  wallOwner?: number;
  evidenceOffset: number;
}

function sameWallContext(a: MatchedRelief, b: MatchedRelief): boolean {
  return a.wallOwner !== undefined && a.wallOwner === b.wallOwner &&
    a.candidate.evidence.image === b.candidate.evidence.image;
}

function selectReliefDefaults(matches: MatchedRelief[]): SemanticCandidate[] {
  const byFaces = new Map<string, MatchedRelief>();
  for (const match of matches) {
    const key = [...match.candidate.faceIndices].sort((a, b) => a - b).join(",");
    const previous = byFaces.get(key);
    if (!previous || (sameWallContext(previous, match) && match.evidenceOffset < previous.evidenceOffset)) {
      byFaces.set(key, match);
    }
  }

  // Contained walls can be alternative boundaries of one surface. Preserve both
  // previews and leave partial overlaps for the user to resolve explicitly.
  const walls = [...byFaces.values()]
    .filter(match => match.wallOwner !== undefined && match.candidate.accepted)
    .sort((a, b) => a.evidenceOffset - b.evidenceOffset ||
      b.candidate.faceIndices.length - a.candidate.faceIndices.length);
  const kept: { match: MatchedRelief; faces: Set<number> }[] = [];
  const unchecked = new Set<string>();
  for (const wall of walls) {
    const faces = new Set(wall.candidate.faceIndices);
    const nested = kept.some(other => sameWallContext(wall, other.match) &&
      (faces.size < other.faces.size
        ? wall.candidate.faceIndices.every(face => other.faces.has(face))
        : other.match.candidate.faceIndices.every(face => faces.has(face))));
    if (nested) unchecked.add(wall.candidate.id);
    else kept.push({ match: wall, faces });
  }
  return [...byFaces.values()].map(({ candidate }) => unchecked.has(candidate.id)
    ? { ...candidate, accepted: false } : candidate);
}

type RibSide = SemanticReliefRibGroup["side"];
type RibFrame = { upper: Point; lower: Point };

function requestedRibSide(name: string): RibSide | undefined {
  const label = name.toLowerCase();
  if (!/(?:斜肋|平行肋|肋条|肋组|\bribs\b|\bslats\b)/.test(label)) return undefined;
  const left = /左侧|左边|左组|\bleft\b/.test(label);
  const right = /右侧|右边|右组|\bright\b/.test(label);
  return left === right ? undefined : left ? "left" : "right";
}

function renderedMedian(faces: number[], { width, height, firstHit }: SemanticReliefRaster): Point | null {
  const ids = new Set(faces);
  const columns = new Uint32Array(width);
  const rows = new Uint32Array(height);
  let count = 0;
  for (let i = 0; i < firstHit.length; i++) {
    if (!ids.has(firstHit[i])) continue;
    columns[i % width]++;
    rows[Math.floor(i / width)]++;
    count++;
  }
  if (!count) return null;
  function median(histogram: Uint32Array) {
    let total = 0;
    const pixel = histogram.findIndex(value => (total += value) > count / 2);
    return (pixel + 0.5) / histogram.length;
  }
  return [median(columns), median(rows)];
}

function ribFrame(matches: MatchedRelief[], image: number, raster: SemanticReliefRaster) {
  const visible = matches.filter(({ candidate }) => candidate.evidence.image === image && candidate.faceIndices.length);
  const slots = visible.filter(match => match.profile === "slot");
  if (slots.length !== 1) return null;
  const upper = renderedMedian(slots[0].candidate.faceIndices, raster);
  if (!upper) return null;
  const lower = visible.flatMap(({ profile, candidate }) => {
    if (profile !== "panel" || candidate.partIds.length !== 1 || candidate.partIds[0] !== slots[0].candidate.partIds[0]) return [];
    const point = renderedMedian(candidate.faceIndices, raster);
    if (!point) return [];
    const separation = point[1] - upper[1];
    return separation > .025 && separation < .24 && Math.abs(point[0] - upper[0]) < separation * .65
      ? [{ point, candidate }] : [];
  });
  if (lower.length !== 1) return null;
  return { model: { upper, lower: lower[0].point },
    source: { upper: slots[0].candidate.evidence.point, lower: lower[0].candidate.evidence.point },
    reserved: new Set([...slots[0].candidate.faceIndices, ...lower[0].candidate.faceIndices]) };
}

function supportsRibSide(point: Point, side: RibSide, frame: RibFrame) {
  const dy = frame.lower[1] - frame.upper[1];
  if (dy <= 0 || point[1] < frame.upper[1] - dy || point[1] > frame.lower[1] + dy) return false;
  const center = frame.upper[0] + (frame.lower[0] - frame.upper[0]) * (point[1] - frame.upper[1]) / dy;
  return (point[0] - center) * (side === "left" ? -1 : 1) > dy * .05;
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
  async function select(observation: Observation, index: number, group?: SemanticReliefProposal): Promise<MatchedRelief | null> {
    const reference = references[observation.image - 1];
    if (!reference || !active()) return null;
    const sourceView = input.viewpoints?.find(item => item.image === observation.image);
    if (sourceView && model.raster.towardCamera &&
        isOppositeAssemblyView(model.raster.towardCamera, sourceView.towardCamera)) return null;
    const options = group ? [group] : rankReliefOptions(model.proposals, observation.profile, observation.targetPoint);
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
    const part = [...input.partIds].find(([, faces]) => faces.includes(first));
    const partId = part?.[0];
    const scopedFaces = observation.profile === "recess-wall" && part ? new Set(part[1]) : undefined;
    const wallOwner = scopedFaces && faceIndices.every(face => scopedFaces.has(face)) ? partId : undefined;
    const evidenceOffset = Math.hypot(selected.point[0] - observation.point[0], selected.point[1] - observation.point[1]);
    return { wallOwner, evidenceOffset, profile: observation.profile, candidate: {
      id: String(index), name: observation.name, kind: "detail", color: null,
      evidence: { image: observation.image, point: selected.point },
      partIds: partId === undefined ? [] : [partId],
      contour, anchor: contour.length ? match.point : null,
      faceIndices, accepted: faceIndices.length > 0,
      geometryRelief: true,
    } };
  }
  const jobs = observed.map((observation, index) => ({ observation, index, side: requestedRibSide(observation.name) }));
  const mapped = await Promise.allSettled(jobs.filter(job => !job.side).map(job => select(job.observation, job.index)));
  if (!active()) return [];
  const fulfilled = (results: PromiseSettledResult<MatchedRelief | null>[]) => results.flatMap(result =>
    result.status === "fulfilled" && result.value ? [result.value] : []);
  const support = fulfilled(mapped);
  const groupJobs = new Map<number, Promise<SemanticReliefRibGroup[]>>();
  const grouped = await Promise.allSettled(jobs.map(async ({ observation, index, side }) => {
    if (!side || !model.ribGroups || !active()) return null;
    const sourceView = input.viewpoints?.find(item => item.image === observation.image);
    const toward = model.raster.towardCamera;
    if (!sourceView || !toward || isOppositeAssemblyView(toward, sourceView.towardCamera)) return null;
    const frame = ribFrame(support, observation.image, model.raster);
    if (!frame) return null;
    const pending = groupJobs.get(observation.image) ?? model.ribGroups(frame.model, active);
    groupJobs.set(observation.image, pending);
    const group = bindSemanticReliefRibGroup(await pending, {
      side, parity: "direct", sourceTowardCamera: sourceView.towardCamera, targetTowardCamera: toward,
    });
    if (!group || !active()) return null;
    const faceIndices = group.faceIndices.filter(face => !frame.reserved.has(face));
    const reference = references[observation.image - 1];
    if (!faceIndices.length || !reference) return null;
    const photo = await findSemanticReliefRibPhotoEvidence(reference.dataUrl, {
      side, parity: "direct", frame: frame.source, hint: observation.point,
    });
    if (!photo || !active() || !supportsRibSide(photo.point, side, frame.source)) return null;
    const selected = await select({ ...observation, point: photo.point, profile: "rib-group" }, index, { ...group, faceIndices });
    if (!selected) return null;
    // The provider can veto the group; the measured rib controls the displayed photo point.
    return { ...selected, candidate: { ...selected.candidate,
      evidence: { image: observation.image, point: photo.point } } };
  }));
  if (!active()) return [];
  const candidates = selectReliefDefaults([...support, ...fulfilled(grouped)]);
  const failure = [...mapped, ...grouped].find(result => result.status === "rejected");
  if (!candidates.length && failure?.status === "rejected") throw failure.reason;
  return candidates;
}
