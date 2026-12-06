import { invoke } from "@tauri-apps/api/core";
import { inside, isSimple, type Point } from "./referenceGeometry";
import type { SemanticReliefProposal, SemanticReliefRaster } from "./semanticReliefGeometry";
import {
  bindBracketChoice, bracketOverlap, bracketSourceFor, comparableBracketOptions, prepareBracketReliefs,
  reliefFaceSamples, type BracketReliefProof, type BracketReliefSource, type PreparedBracketRelief,
} from "./semanticReliefBracket";
import { bindSemanticReliefRibGroup, type SemanticReliefRibGroup } from "./semanticReliefRibGroups";
import { findSemanticReliefRibPhotoEvidence } from "./semanticReliefRibPhoto";
import { prepareVisibleCavitySide, requestedCavitySides, type CavityMesh, type CavityWallFaces } from "./semanticReliefCavity";
import { findCavitySidePhotoEvidence } from "./semanticReliefCavityPhoto";
import { cropBoundBracketSource } from "./semanticReliefBracketCrop";
import type { RegisteredAssemblyView, SemanticCandidate } from "./semanticReference";
import type { VisionConfig, VisionReference } from "./vision";

export interface ReliefModel {
  raster: SemanticReliefRaster;
  proposals: SemanticReliefProposal[];
  refineSlot?: (proposal: SemanticReliefProposal, active: () => boolean) => Promise<number[]>;
  ribGroups?: (frame: RibFrame, active: () => boolean) => Promise<SemanticReliefRibGroup[]>;
  cavity?: {
    mesh: Pick<CavityMesh, "vertices" | "faces">;
    find: (ownerFaces: number[], rearSeed: number[], active: () => boolean) => Promise<CavityWallFaces | null>;
  };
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

const WALL_SIDE_ZH = /(?:左右|前后|上下|[左右前后上下])(?:侧|边|方)?(?:的)?(?=(?:凹槽|凹坑|出纸槽)?(?:内壁|槽壁))/g;
const WALL_SIDE_EN = /\b(?:left|right|front|rear|back|upper|lower)(?:[- ](?:hand|side))?\s+(?=(?:(?:inner|interior|inside|recess)\s+)?walls?\b)/gi;
const WALL_SIDE_AFTER_ZH = /(内壁|槽壁)的?[左右前后上下](?:侧|边|方)/g;
const WALL_SIDE_AFTER_EN = /(\bwalls?)\s+(?:on|at)\s+(?:the\s+)?(?:left|right|front|rear|back|top|bottom)\b/gi;

function withoutWallDirection(text: string) {
  return text.replace(WALL_SIDE_ZH, "").replace(WALL_SIDE_EN, "")
    .replace(WALL_SIDE_AFTER_ZH, "$1").replace(WALL_SIDE_AFTER_EN, "$1");
}

function observedWallLabel(name: string, focus: string) {
  // A broad wall request gives no authority to label an individual facet.
  const scope = focus.split(/[。.!！?？]/, 1)[0];
  return withoutWallDirection(scope) === scope ? withoutWallDirection(name) : name;
}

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
  sharedView: boolean,
): string {
  const canvas = document.createElement("canvas");
  const columns = Math.min(options.length, COLUMNS);
  const tileWidth = sharedView ? 236 : TILE;
  const tileHeight = sharedView ? 224 : TILE;
  const shared = sharedView ? options.reduce<[number, number, number, number]>(([l,t,r,b], option) => [
    Math.min(l, option.bbox[0]), Math.min(t, option.bbox[1]),
    Math.max(r, option.bbox[2]), Math.max(b, option.bbox[3]),
  ], [1, 1, 0, 0]) : undefined;
  canvas.width = columns * tileWidth;
  canvas.height = Math.ceil(options.length / columns) * tileHeight;
  const atlas = canvas.getContext("2d");
  const buffer = document.createElement("canvas");
  const mask = buffer.getContext("2d");
  if (!atlas || !mask) throw Error("Unable to render relief candidates.");
  atlas.fillStyle = "#e8edf1";
  atlas.fillRect(0, 0, canvas.width, canvas.height);
  atlas.font = "bold 17px sans-serif";

  for (const [index, option] of options.entries()) {
    const [left, top, right, bottom] = shared ?? option.bbox;
    const margin = Math.max(7, Math.round((shared ? .13 : .23) *
      Math.max((right - left) * width, (bottom - top) * height)));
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

    const tileX = (index % columns) * tileWidth, tileY = Math.floor(index / columns) * tileHeight;
    const scale = Math.min((tileWidth - 10) / w, (tileHeight - 36) / h);
    const dw = w * scale, dh = h * scale;
    const dx = tileX + (tileWidth - dw) / 2, dy = tileY + (tileHeight - 26 - dh) / 2;
    atlas.drawImage(target, x0 * target.width / width, y0 * target.height / height,
      w * target.width / width, h * target.height / height, dx, dy, dw, dh);
    atlas.imageSmoothingEnabled = scale < 2;
    atlas.drawImage(buffer, dx, dy, dw, dh);
    atlas.imageSmoothingEnabled = true;
    atlas.fillStyle = "#182432";
    atlas.fillText("ID " + option.id, tileX + 9, tileY + tileHeight - 9);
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

function reliefIdentity(name: string) {
  return name.toLowerCase()
    .replace(/左侧|右侧|左端|右端|中央|中间|中部|正中|白色|模塑|可见|表面|区域/g, "")
    .replace(/\b(left|right|central|center|centre|middle|white|molded|moulded|visible|surface|region)\b/g, "")
    .replace(/[^\p{L}\p{N}]/gu, "");
}

function inSourceContext(source: BracketReliefSource, [u, v]: Point) {
  const [width, height] = source.size;
  const [x, y, w, h] = source.bounds;
  return u * width >= x && u * width < x + w && v * height >= y && v * height < y + h;
}

function connectedSurfaceScope(focus: string) {
  const requested = focus.split(/[。；.;]|排除|不包括|exclude|without/i, 1)[0];
  const exclusive = /只识别|只选择|仅识别|仅选择|仅限|单独|\bonly\b|\bjust\b|\bsolely\b/i.test(requested);
  const whole = /完整|整个|整体|全部|全宽|整组|\b(entire|whole|complete)\b/i.test(requested);
  const joined = /以及|与|和|\b(both|and)\b/i.test(requested);
  const limited = /小块|小段|一角|半边|一部分|\b(partial|small patch|only one side)\b/i.test(requested) ||
    exclusive && /局部/.test(requested);
  return { requested, allowed: !limited && (!exclusive || whole),
    full: !limited && (whole || joined && !exclusive) };
}

interface ReliefRecognition {
  config: VisionConfig;
  references: VisionReference[];
  targetDataUrl: string;
  focus: string;
  language: string;
  viewpoints?: readonly RegisteredAssemblyView[];
  bracketReliefs?: readonly BracketReliefProof[];
  directImageSlots?: readonly number[];
  partIds: ReadonlyMap<number, number[]>;
  reliefModel: (active: () => boolean) => Promise<ReliefModel>;
}

export async function suggestSemanticReliefs(input: ReliefRecognition, active: () => boolean): Promise<SemanticCandidate[]> {
  const { config, references, targetDataUrl, focus, language } = input;
  const observed = await invoke<Observation[]>("observe_semantic_reliefs", { config, references, targetDataUrl, focus, language });
  if (!active() || !observed.length) return [];
  const model = await input.reliefModel(active);
  if (!active() || !model.proposals.length) return [];
  const firstBracketId = 1 + model.proposals.reduce((maximum, proposal) => Math.max(maximum, proposal.id), 0);
  const scope = connectedSurfaceScope(focus);
  const brackets = scope.allowed
    ? prepareBracketReliefs(input.bracketReliefs, model.raster, input.partIds, firstBracketId) : [];
  const samples = brackets.length ? reliefFaceSamples(model.raster) : new Map<number, number>();
  const target = new Image();
  target.src = targetDataUrl;
  await target.decode();
  if (!active()) return [];
  async function select(
    observation: Observation, index: number, group?: SemanticReliefProposal,
    bracket?: { relief: PreparedBracketRelief; source: BracketReliefSource; observed: Point;
      alternatives: SemanticReliefProposal[]; cropRetry: { used: boolean } },
  ): Promise<MatchedRelief | null> {
    const reference = references[observation.image - 1];
    if (!reference || !active()) return null;
    const sourceView = input.viewpoints?.find(item => item.image === observation.image);
    if (sourceView && model.raster.towardCamera &&
        isOppositeAssemblyView(model.raster.towardCamera, sourceView.towardCamera)) return null;
    const options = group ? [group] : bracket ? [bracket.relief.proposal, ...bracket.alternatives] :
      rankReliefOptions(model.proposals, observation.profile, observation.targetPoint);
    if (!options.length || bracket && options.length < 2) return null;
    const atlasDataUrl = drawReliefAtlas(target, model.raster, options, !!bracket);
    const selected = await invoke<ReliefSelection | null>("choose_semantic_relief", {
      config, reference, targetDataUrl, atlasDataUrl, ids: options.map(p => p.id), observation,
    });
    if (!selected || !active()) return null;
    let match = options.find(p => p.id === selected.id);
    if (!match || (observation.profile === "slot" && !isSlotFloor(match))) return null;
    let verifiedPoint = selected.point;
    let photoPoint: Point | null = verifiedPoint;
    if (bracket) {
      const complete = bracket.relief.proposal;
      if (match.id !== complete.id) {
        if (bracket.relief.kind !== "lower" || !scope.full) return null;
        const { containment, coverage } = bracketOverlap(complete, match, samples);
        if (containment < .85 || coverage < .45) return null;
        match = complete;
      }
      photoPoint = bindBracketChoice(bracket.source, bracket.observed, selected.point);
      if (!photoPoint && bracket.relief.kind === "lower" && scope.full &&
          selected.id === complete.id && !bracket.cropRetry.used) {
        // The whole locked surface already won. Try locating its material in the
        // independently bound source band, without extending its exterior edge.
        bracket.cropRetry.used = true;
        const crop = await cropBoundBracketSource(reference.dataUrl, bracket.source).catch(() => null);
        const cropPoint = crop?.intoCrop(bracket.source.point);
        if (crop && cropPoint && active()) {
          const retry = await invoke<ReliefSelection | null>("choose_semantic_relief", {
            config, reference: { ...reference, dataUrl: crop.dataUrl }, targetDataUrl,
            atlasDataUrl: drawReliefAtlas(target, model.raster, [complete], true), ids: [complete.id],
            observation: { ...observation, point: cropPoint },
          }).catch(() => null);
          const original = retry?.id === complete.id ? crop.intoOriginal(retry.point) : null;
          if (original && active()) {
            verifiedPoint = original;
            photoPoint = bindBracketChoice(bracket.source, bracket.observed, original);
          }
        }
      }
    }
    if (!photoPoint) return null;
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
    const evidenceOffset = Math.hypot(verifiedPoint[0] - observation.point[0], verifiedPoint[1] - observation.point[1]);
    return { wallOwner, evidenceOffset, profile: observation.profile, candidate: {
      id: String(index), name: observation.name, kind: "detail", color: null,
      evidence: { image: observation.image, point: photoPoint },
      partIds: partId === undefined ? [] : [partId],
      contour, anchor: contour.length ? match.point : null,
      faceIndices, accepted: faceIndices.length > 0,
      geometryRelief: true,
    } };
  }
  const requestedWalls = requestedCavitySides(focus);
  const rearName = /后(?:侧|方)?(?:的)?(?:内壁|槽壁|壁)|\b(?:rear|back)\s+(?:inner\s+|interior\s+)?wall\b/i;
  const intended = focus.split(/排除|不包括|不包含|\bexclude\b|\bwithout\b/i, 1)[0];
  const broadWall = requestedWalls.length > 0 && rearName.test(intended);
  const exclusiveWall = /只识别|仅识别|只选择|仅选择|\b(?:only|solely)\b/i.test(intended);
  const jobs = observed.map((observation, index) => {
    const names = requestedCavitySides(observation.name);
    const isWall = observation.profile === "recess-wall" || observation.profile === "recess" || names.length > 0;
    let cavitySide: "left" | "right" | null = null;
    const allowRear = broadWall && rearName.test(observation.name);
    const scopedWall = requestedWalls.length > 0 && (isWall || exclusiveWall) && !allowRear;
    if (scopedWall) {
      if (names.length === 1 && requestedWalls.includes(names[0])) cavitySide = names[0];
      else if (isWall && !names.length && !rearName.test(observation.name) && requestedWalls.length === 1) cavitySide = requestedWalls[0];
    }
    return {
      observation: observation.profile === "recess-wall"
        ? { ...observation, name: observedWallLabel(observation.name, focus) }
        : observation,
      index, side: requestedRibSide(observation.name), scopedWall, cavitySide,
    };
  });
  const bracketMatches: MatchedRelief[] = [];
  const confirmedBrackets: { relief: PreparedBracketRelief; identities: ReadonlySet<string> }[] = [];
  const covered = new Set<number>();
  for (const relief of brackets) {
    if (!active()) return [];
    const scoped = jobs.flatMap(({ observation, index, side, scopedWall }) => {
      if (side || scopedWall || covered.has(index) || !["panel", "strip"].includes(observation.profile)) return [];
      const source = bracketSourceFor(relief, observation.image, observation.point);
      return source ? [{ observation, source, index }] : [];
    });
    if (!scoped.length) continue;
    // A staged candidate may combine the separately named patches on one source surface.
    const { observation, source, index } = scoped[0];
    const directlySupported = new Set(scoped.map(item => item.index));
    const [left, top, right, bottom] = relief.proposal.bbox;
    const tolerance = Math.max(.035, .12 * Math.max(right - left, bottom - top));
    // Rough locked-view positions can clarify the requested scope. Only the source-verified
    // observation above supplies evidence for the compound; these neighbors are not source votes.
    const neighbors = jobs.filter(job => job.observation.image === source.image && !job.side && !job.scopedWall &&
      ["panel", "strip"].includes(job.observation.profile) && !covered.has(job.index) &&
      (directlySupported.has(job.index) || (job.observation.targetPoint &&
        candidateDistance(job.observation.targetPoint, relief.proposal.bbox) <= tolerance)));
    const names = [...new Set(neighbors.map(item => item.observation.name))];
    const joined = names.join(" / ");
    const connectedName = language === "zh" ? "请求的完整连续模塑表面" : "Requested complete connected molded surface";
    const displayName = names.length > 1 && Array.from(joined).length <= 42 ? joined :
      names.length > 1 || scope.full ? connectedName : observation.name;
    const name = relief.kind === "lower" ? observation.name : scope.full ? connectedName : displayName;
    const scopedObservation = { ...observation, name, profile: "panel", point: source.point };
    const ranked = rankReliefOptions(model.proposals, scopedObservation.profile, observation.targetPoint).slice(0, 2);
    const proof = { relief, source, observed: observation.point, cropRetry: { used: false } };
    let match = await select(scopedObservation, index, undefined, { ...proof, alternatives: ranked }).catch(() => null);
    if (!match && scope.full && active()) {
      // Recrop changes the geometric hypotheses, not the number of chances for an identical atlas.
      const offered = new Set(ranked.map(candidate => candidate.id));
      const alternatives = comparableBracketOptions(relief.proposal, model.proposals, samples);
      const additional = alternatives.some(candidate => !offered.has(candidate.id))
        ? alternatives : comparableBracketOptions(relief.proposal, model.proposals, samples, offered);
      if (additional.length) {
        match = await select(scopedObservation, index, undefined, {
          ...proof, alternatives: [...additional, ...ranked.filter(candidate =>
            !additional.some(other => other.id === candidate.id))].slice(0, 2),
        }).catch(() => null);
      }
    }
    if (!match) {
      // When the native lower surface and observation agreed, an unverified whole request
      // cannot be replaced by a nearby arbitrary old fragment. Local and unproven requests use the usual path.
      if (relief.kind === "lower" && scope.full) {
        for (const item of scoped) covered.add(item.index);
      }
      continue;
    }
    bracketMatches.push({ ...match, candidate: { ...match.candidate, name: displayName } });
    const supportsDifferentPart = (item: Observation) => brackets.some(other => other !== relief &&
      bracketSourceFor(other, item.image, item.point));
    const identities = new Set<string>();
    if (scope.full) {
      const intent = reliefIdentity(scope.requested);
      for (const { observation: related, index: relatedIndex, side } of jobs) {
        if (side || !["panel", "strip"].includes(related.profile) ||
            related.image !== source.image || supportsDifferentPart(related)) continue;
        const identity = reliefIdentity(related.name);
        if (identity.length < 2) continue;
        // A name is supported by an actual matching source observation, or a named part
        // of this requested group within the verified photograph's local context.
        if (directlySupported.has(relatedIndex) ||
            (intent.includes(identity) && inSourceContext(source, related.point))) identities.add(identity);
      }
    }
    confirmedBrackets.push({ relief, identities });
    for (const item of neighbors) {
      if (!supportsDifferentPart(item.observation)) covered.add(item.index);
    }
  }
  const mapped = await Promise.allSettled(jobs
    .filter(job => !job.side && !job.scopedWall && !covered.has(job.index))
    .map(job => select(job.observation, job.index)));
  if (!active()) return [];
  const fulfilled = (results: PromiseSettledResult<MatchedRelief | null>[]) => results.flatMap(result =>
    result.status === "fulfilled" && result.value ? [result.value] : []);
  const ordinary = fulfilled(mapped).map(match => {
    const { candidate } = match;
    // A loose observation can still produce an ordinary candidate after the compound matched.
    // Keep its preview without selecting almost all of the same visible faces a second time.
    const identity = reliefIdentity(candidate.name);
    const origin = jobs[Number(candidate.id)]?.observation;
    const duplicate = confirmedBrackets.some(({ relief, identities }) =>
      bracketOverlap(relief.proposal, candidate, samples).containment >= .9 ||
      (origin && candidate.partIds.includes(relief.partId) && identities.has(identity) &&
        !brackets.some(other => other !== relief && bracketSourceFor(other, origin.image, origin.point))));
    return duplicate ? { ...match, candidate: { ...candidate, accepted: false } } : match;
  });
  const support = [...bracketMatches, ...ordinary];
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
  const cavityModel = model.cavity;
  const explicit = jobs.filter(job => job.cavitySide && input.directImageSlots?.includes(job.observation.image));
  const sideChoices: { observation: Observation; index: number; proposal: SemanticReliefProposal }[] = [];
  if (cavityModel && explicit.length && active()) {
    // A seed is geometric support, not an observation of a requested side.
    // Retain one physically reconstructed cavity, even when both complete
    // and partial proposals identify the same rear plane.
    const cavities: { walls: CavityWallFaces; ownerFaces: number[] }[] = [];
    const seeds = completeWalls(model.proposals, null).sort((a, b) => b.pixels - a.pixels).slice(0, 4);
    for (const seed of seeds) {
      if (!active()) return [];
      const owners = [...input.partIds.values()].filter(faces => {
        const owner = new Set(faces);
        return seed.faceIndices.every(id => owner.has(id));
      });
      if (owners.length !== 1) continue;
      const walls = await cavityModel.find(owners[0], seed.faceIndices, active);
      if (!walls) continue;
      const same = cavities.some(previous => previous.walls.left.join(",") === walls.left.join(",") &&
        previous.walls.right.join(",") === walls.right.join(","));
      if (!same) cavities.push({ walls, ownerFaces: owners[0] });
    }
    if (cavities.length === 1) for (const { cavitySide, observation, index } of explicit) {
      if (!cavitySide || !active()) continue;
      const reference = references[observation.image - 1];
      const { walls, ownerFaces } = cavities[0];
      const visible = prepareVisibleCavitySide(walls[cavitySide], model.raster, cavitySide === "left" ? 701 : 702);
      if (!visible || !reference) continue;
      const proof = await findCavitySidePhotoEvidence(reference.dataUrl, {
        side: cavitySide, parity: "direct", rearPoint: observation.point, mesh: cavityModel.mesh, walls, ownerFaces,
      });
      if (!proof || !active()) continue;
      const name = language === "zh" ? (cavitySide === "left" ? "凹腔左侧内壁" : "凹腔右侧内壁") :
        (cavitySide === "left" ? "Left inner wall" : "Right inner wall");
      sideChoices.push({
        observation: { ...observation, name, profile: "recess-wall", point: proof.point },
        index, proposal: visible,
      });
    }
  }
  if (!active()) return [];
  const sided = await Promise.allSettled(sideChoices.map(async ({ observation, index, proposal }) => {
    const selected = await select(observation, index, proposal);
    return selected && { ...selected, candidate: {
      ...selected.candidate, evidence: { image: observation.image, point: observation.point },
    } };
  }));
  if (!active()) return [];
  const candidates = selectReliefDefaults([...support, ...fulfilled(grouped), ...fulfilled(sided)]);
  const failure = [...mapped, ...grouped, ...sided].find(result => result.status === "rejected");
  if (!candidates.length && failure?.status === "rejected") throw failure.reason;
  return candidates;
}
