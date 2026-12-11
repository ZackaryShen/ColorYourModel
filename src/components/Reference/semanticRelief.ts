import { invoke } from "@tauri-apps/api/core";
import { inside, isSimple, type Point } from "./referenceGeometry";
import type { SemanticReliefProposal, SemanticReliefRaster } from "./semanticReliefGeometry";
import {
  bindBracketChoice, bracketOverlap, bracketSourceFor, comparableBracketOptions, prepareBracketReliefs,
  reliefFaceSamples, type BracketReliefProof, type BracketReliefSource, type PreparedBracketRelief,
} from "./semanticReliefBracket";
import { bindSemanticReliefRibGroup, type SemanticReliefRibGroup } from "./semanticReliefRibGroups";
import { findSemanticReliefRibPhotoEvidence } from "./semanticReliefRibPhoto";
import { findRearSlotPhotoEvidence } from "./semanticReliefRearSlotPhoto";
import { findInvertedTrianglePhotoEvidence } from "./semanticReliefTrianglePhoto";
import {
  chooseCavityRearProposal, prepareManualCavitySide, prepareVisibleCavitySide, requestedCavitySides, requestsCavityRear,
  type CavityMesh, type CavityWallFaces,
} from "./semanticReliefCavity";
import { findCavityRearPhotoEvidence, findCavitySidePhotoEvidence, type VerifyCavitySource } from "./semanticReliefCavityPhoto";
import { cropBoundBracketSource, markChinAnchor } from "./semanticReliefBracketCrop";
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
  focus?: string;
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

function hasInsetWallDepth(surface: NonNullable<SemanticReliefProposal["surface"]>) {
  return surface.insetFraction > .025 && surface.insetCoverage > .65;
}

function completeWalls(proposals: readonly SemanticReliefProposal[], target: Point | null) {
  // A wall must descend below the adjacent rim and meet it obliquely.
  const surfaces = proposals.filter(({ surface }) =>
    surface && surface.rimAlignment < .75 && hasInsetWallDepth(surface));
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

async function findUniqueCavity(model: ReliefModel, partIds: ReadonlyMap<number, number[]>, active: () => boolean) {
  if (!model.cavity || !active()) return null;
  const cavities: { walls: CavityWallFaces; ownerFaces: number[] }[] = [];
  const seeds = completeWalls(model.proposals, null).sort((a, b) => b.pixels - a.pixels).slice(0, 4);
  for (const seed of seeds) {
    if (!active()) return null;
    const owners = [...partIds.values()].filter(faces => {
      const owner = new Set(faces);
      return seed.faceIndices.every(id => owner.has(id));
    });
    if (owners.length !== 1) continue;
    const walls = await model.cavity.find(owners[0], seed.faceIndices, active);
    if (!walls) continue;
    // Complete and partial rear seeds can lead to the same physical cavity.
    const same = cavities.some(previous => previous.walls.left.join(",") === walls.left.join(",") &&
      previous.walls.right.join(",") === walls.right.join(","));
    if (!same) cavities.push({ walls, ownerFaces: owners[0] });
  }
  return active() && cavities.length === 1 ? cavities[0] : null;
}

export async function prepareManualCavityLeftWall(
  model: ReliefModel, partIds: ReadonlyMap<number, number[]>, active: () => boolean,
) {
  const cavity = await findUniqueCavity(model, partIds, active);
  if (!cavity) return null;
  const patch = prepareManualCavitySide(cavity.walls.left, model.raster, 701);
  if (!patch) return null;
  return {
    proposal: patch.proposal,
    acceptsPick: (point: Point, face: number | null) => active() && patch.acceptsPick(point, face),
  };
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
  widerContext = false,
): string {
  const canvas = document.createElement("canvas");
  const columns = Math.min(options.length, COLUMNS);
  const tileWidth = sharedView || widerContext ? 236 : TILE;
  const tileHeight = sharedView || widerContext ? 224 : TILE;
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
    const margin = Math.max(7, Math.round((widerContext ? 1.1 : shared ? .13 : .23) *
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
  registeredWall?: boolean;
  evidenceOffset: number;
  sourceHint?: Point;
}

function sameWallContext(a: MatchedRelief, b: MatchedRelief): boolean {
  return a.wallOwner !== undefined && a.wallOwner === b.wallOwner &&
    a.candidate.evidence.image === b.candidate.evidence.image;
}

function selectReliefDefaults(matches: MatchedRelief[]): SemanticCandidate[] {
  const registeredWalls = matches.filter(match => match.registeredWall);
  const byFaces = new Map<string, MatchedRelief>();
  for (const match of matches) {
    // The chooser can attach the same photo pin to an unrelated surface. Prefer
    // the confirmed cavity for duplicate labels at the same spot on the source.
    if (!match.registeredWall && registeredWalls.some(wall => {
      if (!sameWallContext(match, wall) ||
          match.candidate.name.trim().toLowerCase() !== wall.candidate.name.trim().toLowerCase()) return false;
      const [x, y] = match.candidate.evidence.point;
      const [a, b] = wall.candidate.evidence.point;
      return Math.hypot(x - a, y - b) <= .025;
    })) continue;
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

const ribLabel = /斜肋|平行肋|肋条|肋组|\bribs?\b|\bslats?\b/i;
const rearShieldLabel = /(?:中央|中心|中部|中间).{0,6}(?:盾形|凸台|凸起的?板)|盾形(?:板|凸台)|\b(?:central|center|centre)[ -](?:(?:white|raised|molded|moulded) )*shield\b|\b(?:central|center|centre)[ -](?:white )?raised panel\b/i;
const rearSlotLabel = /槽底|(?:细长|横向|水平)(?:凹)?槽|\bslot\b/i;
const rearLocation = /背面|背部|背视|后视|后部|后壳|\b(?:rear|back|backside)\b/i;
const invertedTriangleLabel = /倒三角|\b(?:inverted|downward[- ]pointing|down[- ]pointing)\s+triang/i;
const invertedTriangleName = /(?:倒三角(?:形)?(?:标记|标志|徽记|浮雕|凹槽)?|^(?:(?:small|central|rear|recessed)\s+)*(?:inverted|downward[- ]pointing|down[- ]pointing)\s+triangle(?:\s+(?:mark|emblem|recess))?)$/i;

function isRearShield(observation: Observation) {
  return observation.profile === "panel" && rearShieldLabel.test(observation.name) && !rearSlotLabel.test(observation.name);
}

function isRaisedShieldProposal({ bbox: [left, top, right, bottom], surface }: SemanticReliefProposal) {
  const width = right - left, height = bottom - top;
  // A compact raised panel has a coherent rim and projects out from its surroundings.
  return !!surface && width > 0 && height > 0 && Math.max(width, height) < 1.75 * Math.min(width, height) &&
    surface.rimAlignment >= .9 && surface.insetFraction < -.012 && surface.insetCoverage < .2;
}

function requestedRibSide(name: string): RibSide | undefined {
  if (!ribLabel.test(name)) return undefined;
  const label = name.toLowerCase();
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
  const lower = visible.flatMap(({ profile, candidate, sourceHint }) => {
    if (profile !== "panel" || candidate.partIds.length !== 1 || candidate.partIds[0] !== slots[0].candidate.partIds[0]) return [];
    const point = renderedMedian(candidate.faceIndices, raster);
    if (!point) return [];
    const separation = point[1] - upper[1];
    return separation > .025 && separation < .24 && Math.abs(point[0] - upper[0]) < separation * .65
      ? [{ point, candidate, sourceHint }] : [];
  });
  if (lower.length !== 1) return null;
  return { model: { upper, lower: lower[0].point },
    source: { upper: slots[0].candidate.evidence.point, lower: lower[0].candidate.evidence.point },
    slot: slots[0], shieldHint: lower[0].sourceHint,
    reserved: new Set([...slots[0].candidate.faceIndices, ...lower[0].candidate.faceIndices]) };
}

function supportsRibSide(point: Point, side: RibSide, frame: RibFrame) {
  const dy = frame.lower[1] - frame.upper[1];
  if (dy <= 0 || point[1] < frame.upper[1] - dy || point[1] > frame.lower[1] + dy) return false;
  const center = frame.upper[0] + (frame.lower[0] - frame.upper[0]) * (point[1] - frame.upper[1]) / dy;
  return (point[0] - center) * (side === "left" ? -1 : 1) > dy * .05;
}

function isAlignedPhotoFrame({ upper, lower }: RibFrame) {
  const separation = lower[1] - upper[1];
  return separation >= .04 && separation <= .32 && Math.abs(lower[0] - upper[0]) <= .65 * separation;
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

const wholeSurface = /完整|整个|整体|全部|全宽|整组|\b(entire|whole|complete)\b/i;

function connectedSurfaceScope(focus: string) {
  const [positive, exclusions = ""] = focus.split(/排除|不包括|不包含|避免|避开|\bexclud(?:e[sd]?|ing)\b|\bwithout\b|\bavoid\b/i, 2);
  const requested = positive.split(/[。；.;]/, 1)[0];
  const excluded = exclusions.split(/[。；.;]/, 1)[0];
  const exclusive = /只识别|只选择|仅识别|仅选择|仅限|单独|\bonly\b|\bjust\b|\bsolely\b/i.test(requested);
  const whole = wholeSurface.test(requested);
  const joined = /以及|与|和|\b(both|and)\b/i.test(requested);
  const limited = /小块|小段|一角|半边|一部分|\b(partial|small patch|only one side)\b/i.test(requested) ||
    exclusive && /局部/.test(requested);
  return { positive, requested, excluded, exclusive, allowed: !limited && (!exclusive || whole),
    full: !limited && (whole || joined && !exclusive) };
}

const upperBracket = /眉框|眉弓|\b(?:eye)?brow[ -](?:frame|ridge|rim|surround|trim)\b/i;
const lowerBracket = /下颌(?:折缘|折边|外沿|外缘|边缘|完整|表面)|下巴(?:外沿|外缘|边缘|折边)|(?:下颌|下巴)(?=$|[、，。\s])|\bchin(?:[ -](?:fold|rim|edge|frame|surround|surface|trim)\b|(?=\s*(?:$|[,.;]|\band\b)))/i;
const bracketSeat = /徽块座|徽标座|\bbadge[ -](?:seat|mount|base|holder)\b/i;
const coordinatedTargets = /[、，,。；.;]|以及|及(?!其)|与|和|并且|或|\b(?:and|or|plus|also|along with|as well as)\b/i;

type BracketKind = NonNullable<BracketReliefProof["kind"]>;

function namedBracketKinds(name: string, includeSeat = false): BracketKind[] {
  const kinds: BracketKind[] = [];
  if (upperBracket.test(name) || (includeSeat && bracketSeat.test(name))) kinds.push("upper");
  if (lowerBracket.test(name)) kinds.push("lower");
  return kinds;
}

function isExclusiveBracketScope(instruction: string, kind: BracketKind) {
  const head = (kind === "upper" ? upperBracket : lowerBracket).exec(instruction);
  if (!head) return false;
  const lead = instruction.slice(0, head.index);
  // Ignore conjunctions within a positional description before the named target.
  const clauses = lead.split(/上方|下方|上沿之外|下沿之外|\b(?:above|below|outside|beneath)\b/i);
  const prefix = clauses[clauses.length - 1];
  const [end, ...companions] = instruction.slice(head.index + head[0].length).split(coordinatedTargets);
  return !coordinatedTargets.test(prefix) && wholeSurface.test(prefix + end) &&
    companions.filter(part => part.trim()).every(part => namedBracketKinds(part, true).includes(kind));
}

function isBadgeSeatTarget(instruction: string) {
  const seat = bracketSeat.exec(instruction);
  if (!seat) return false;
  const brow = upperBracket.exec(instruction);
  if (!brow) return !coordinatedTargets.test(instruction.replace(/[、，,。.;\s]+$/, ""));
  const seatEnd = seat.index + seat[0].length;
  const browEnd = brow.index + brow[0].length;
  const before = instruction.slice(0, Math.min(seat.index, brow.index));
  const after = instruction.slice(Math.max(seatEnd, browEnd)).replace(/[、，,。.;\s]+$/, "");
  if (coordinatedTargets.test(before) || coordinatedTargets.test(after)) return false;
  return brow.index < seat.index
    ? /^(?:的)?(?:中央|中间|中部|中心)|^['’]s\s+(?:central|center|centre|middle)\b/i.test(instruction.slice(browEnd, seat.index))
    : /^\s*(?:[（(]\s*)?(?:位于|在|\b(?:within|inside|of)\b)/i.test(instruction.slice(seatEnd, brow.index));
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
  cavityHosts?: readonly { start: number; end: number; image: number; point: Point; color?: string }[];
  verifyCavitySource?: VerifyCavitySource;
  verifyRearSlotSource?: VerifyCavitySource;
  partIds: ReadonlyMap<number, number[]>;
  reliefModel: (active: () => boolean) => Promise<ReliefModel>;
}

export async function suggestSemanticReliefs(input: ReliefRecognition, active: () => boolean): Promise<SemanticCandidate[]> {
  const { config, references, targetDataUrl, focus, language } = input;
  const scope = connectedSurfaceScope(focus);
  const explicitRibs = ribLabel.test(scope.positive);
  const rearScope = rearLocation.test(scope.positive);
  const rearRibScope = explicitRibs && rearScope;
  const requiresVisibleTriangle = rearScope && invertedTriangleLabel.test(scope.positive);
  const excludesRearTriangle = rearScope && invertedTriangleLabel.test(scope.excluded);
  const chinRequested = scope.exclusive && scope.full &&
    !lowerBracket.test(scope.excluded) && isExclusiveBracketScope(scope.positive, "lower");
  const hasChinAnchor = chinRequested && input.bracketReliefs?.some(proof =>
    proof.kind === "lower" && proof.sources.some(source => source.verifiedAnchor === true));
  const requestedWalls = requestedCavitySides(focus);
  const requestsRear = requestsCavityRear(focus);
  const verifyRearSource = requestsRear ? input.verifyCavitySource : undefined;
  const verifySingleSide = !requestsRear && requestedWalls.length === 1 && references.length === 1 &&
    input.directImageSlots?.includes(1) ? input.verifyCavitySource : undefined;
  const observed = await invoke<Observation[]>("observe_semantic_reliefs", { config, references, targetDataUrl, focus, language });
  if (!active() || (!observed.length && !verifyRearSource && !verifySingleSide && !hasChinAnchor)) return [];
  const model = await input.reliefModel(active);
  if (!active() || !model.proposals.length) return [];
  const firstBracketId = 1 + model.proposals.reduce((maximum, proposal) => Math.max(maximum, proposal.id), 0);
  const seatScope = scope.exclusive && isBadgeSeatTarget(scope.positive);
  const brackets = scope.allowed || seatScope
    ? prepareBracketReliefs(input.bracketReliefs, model.raster, input.partIds, firstBracketId) : [];
  const requestedBrackets = new Set(scope.full && !seatScope ? namedBracketKinds(scope.requested) : []);
  const excludedBrackets = new Set(namedBracketKinds(scope.excluded));
  const requiredBrackets = new Set(brackets.flatMap(({ kind }) => kind && requestedBrackets.has(kind) ? [kind] : []));
  const [singleBracket] = requestedBrackets;
  const onlyBracket = scope.exclusive && singleBracket && requestedBrackets.size === 1 && requiredBrackets.has(singleBracket) &&
    isExclusiveBracketScope(scope.positive, singleBracket) ? singleBracket : undefined;
  const samples = brackets.length ? reliefFaceSamples(model.raster) : new Map<number, number>();
  const seatContext = seatScope ? brackets.find(({ kind }) => kind === "upper")?.proposal : undefined;
  const excludedGeometry = brackets.filter(({ kind }) => kind && excludedBrackets.has(kind) && !(seatScope && kind === "upper"));
  const isExcludedBracket = (kinds: readonly BracketKind[]) => kinds.some(kind => excludedBrackets.has(kind));
  const isExcludedSurface = (proposal: Pick<SemanticReliefProposal, "faceIndices">) =>
    excludedGeometry.some(({ proposal: complete }) => bracketOverlap(complete, proposal, samples).containment >= .9);
  const isSeatCandidate = (proposal: SemanticReliefProposal) => {
    if (!seatContext) return true;
    const [left, , right] = seatContext.bbox;
    const [l, , r] = proposal.bbox;
    const width = right - left;
    const { containment, coverage } = bracketOverlap(seatContext, proposal, samples);
    // A central seat is a contained local surface in the middle third of its parent.
    return containment >= .9 && coverage < .5 && r - l <= width / 2 &&
      Math.abs((l + r - left - right) / 2) <= width / 6;
  };
  const ordinaryProposals = seatContext ? model.proposals.filter(isSeatCandidate) : model.proposals;
  const target = new Image();
  target.src = targetDataUrl;
  await target.decode();
  if (!active()) return [];
  async function wallAtRegisteredTarget(observation: Observation,
    view: RegisteredAssemblyView | undefined, ranked: SemanticReliefProposal[] | null,
  ) {
    const cavity = model.cavity;
    if (!cavity || !view || observation.profile !== "recess-wall" || !observation.targetPoint) return undefined;
    const { width, height, firstHit } = model.raster;
    const [x, y] = observation.targetPoint;
    if (x < 0 || x >= 1 || y < 0 || y >= 1) return undefined;
    const face = firstHit[Math.floor(y * height) * width + Math.floor(x * width)];
    if (ranked?.some(proposal => proposal.faceIndices.includes(face))) return undefined;
    const owner = [...input.partIds.values()].find(faces => faces.includes(face));
    if (!owner || !input.cavityHosts?.some(host => host.image === view.image &&
      owner.length === host.end - host.start && owner.every(id => id >= host.start && id < host.end))) return undefined;
    const proposal = ordinaryProposals.filter(({ surface, faceIndices }) =>
      surface && (!ranked || surface.rimAlignment >= .75) && hasInsetWallDepth(surface) && faceIndices.includes(face))
      .sort((a, b) => b.pixels - a.pixels)[0];
    if (!proposal) return undefined;
    // The foreground edge can dominate the visible rim normal. In that case use the
    // connected cavity and its paired sides to establish the wall independently.
    const walls = await cavity.find(owner, proposal.faceIndices, active);
    if (!walls || !active()) return undefined;
    const [a, b] = walls.axes.inward;
    const [u, v] = view.towardCamera;
    const rear = new Set(walls.rear);
    return a * u + b * v >= .94 && proposal.faceIndices.every(id => rear.has(id)) ? proposal : undefined;
  }
  async function select(
    observation: Observation, index: number, group?: SemanticReliefProposal,
    bracket?: { relief: PreparedBracketRelief; source: BracketReliefSource; observed: Point;
      alternatives: SemanticReliefProposal[]; cropRetry: { used: boolean }; exact?: boolean },
    widerContext = false,
  ): Promise<MatchedRelief | null> {
    const reference = references[observation.image - 1];
    if (!reference || !active()) return null;
    const sourceView = input.viewpoints?.find(item => item.image === observation.image);
    if (sourceView && model.raster.towardCamera &&
        isOppositeAssemblyView(model.raster.towardCamera, sourceView.towardCamera)) return null;
    const ranked = group ? (isSeatCandidate(group) ? [group] : []) : bracket ? [bracket.relief.proposal, ...bracket.alternatives] :
      rankReliefOptions(ordinaryProposals, observation.profile, observation.targetPoint);
    const verifiedWall = !group && !bracket && observation.profile === "recess-wall"
      ? await wallAtRegisteredTarget(observation, sourceView, ranked) : undefined;
    if (!active()) return null;
    const candidates = verifiedWall ? [verifiedWall] : ranked;
    const requiresRaisedShield = rearRibScope && !!input.verifyRearSlotSource && isRearShield(observation);
    const options = candidates.filter(candidate => !isExcludedSurface(candidate) &&
      (!requiresRaisedShield || isRaisedShieldProposal(candidate)));
    if (!options.length || bracket && options.length < 2) return null;
    const atlasDataUrl = drawReliefAtlas(target, model.raster, options, !!bracket, widerContext);
    const selected = await invoke<ReliefSelection | null>("choose_semantic_relief", {
      config, reference, targetDataUrl, atlasDataUrl, ids: options.map(p => p.id), observation,
    });
    if (!selected || !active()) return null;
    let match = options.find(p => p.id === selected.id);
    if (!match || (observation.profile === "slot" && !isSlotFloor(match))) return null;
    let verifiedPoint = selected.point;
    let photoPoint: Point | null = verifiedPoint;
    if (requiresVisibleTriangle && observation.profile === "triangle") {
      const hints = [selected.point, observation.point];
      const verify = reference.view === "oblique" ? input.verifyRearSlotSource : undefined;
      photoPoint = reference.view === "front" ? null :
        await findInvertedTrianglePhotoEvidence(reference.dataUrl, hints, ...(verify ? [verify] : []));
      if (!photoPoint || !active()) return null;
      verifiedPoint = photoPoint;
    }
    if (bracket) {
      const complete = bracket.relief.proposal;
      if (match.id !== complete.id) {
        if (bracket.exact || bracket.relief.kind !== "lower" || !scope.full) return null;
        const { containment, coverage } = bracketOverlap(complete, match, samples);
        if (containment < .85 || coverage < .45) return null;
        match = complete;
      }
      // Recovery independently checks the marked source point. The chooser still has to select the exact locked surface.
      photoPoint = bracket.exact ? bracket.source.point : bindBracketChoice(bracket.source, bracket.observed, selected.point);
      if (bracket.exact) verifiedPoint = bracket.source.point;
      if (!photoPoint && !bracket.exact && bracket.relief.kind === "lower" && scope.full &&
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
    return { wallOwner, registeredWall: !!verifiedWall, evidenceOffset, profile: observation.profile, sourceHint: observation.point, candidate: {
      id: String(index), name: observation.name, kind: "detail", color: null,
      evidence: { image: observation.image, point: photoPoint },
      partIds: partId === undefined ? [] : [partId],
      contour, anchor: contour.length ? match.point : null,
      faceIndices, accepted: faceIndices.length > 0,
      geometryRelief: true,
    } };
  }
  const intended = focus.split(/排除|不包括|不包含|\bexclude\b|\bwithout\b/i, 1)[0];
  const broadWall = requestedWalls.length > 0 && requestsRear;
  const exclusiveWall = /只识别|仅识别|只选择|仅选择|\b(?:only|solely)\b/i.test(intended);
  const jobs = observed.map((hit, index) => {
    let observation = hit;
    if (["recess", "other"].includes(hit.profile)) {
      // A molded triangle can be recessed. Its shape still needs triangle geometry and physical photo evidence.
      if ((requiresVisibleTriangle || excludesRearTriangle) && invertedTriangleName.test(hit.name.trim())) {
        observation = { ...hit, profile: "triangle" };
      } else if (rearRibScope && rearSlotLabel.test(hit.name)) {
        observation = { ...hit, profile: "slot" };
      }
    }
    const names = requestedCavitySides(observation.name);
    const isWall = observation.profile === "recess-wall" || observation.profile === "recess" || names.length > 0;
    let cavitySide: "left" | "right" | null = null;
    const namesRear = requestsCavityRear(observation.name);
    const allowRear = broadWall && namesRear && !verifyRearSource;
    const scopedWall = !!verifyRearSource && (namesRear || (!names.length && isWall)) ||
      requestedWalls.length > 0 && (isWall || exclusiveWall) && !allowRear;
    if (scopedWall) {
      if (names.length === 1 && requestedWalls.includes(names[0])) cavitySide = names[0];
      else if (isWall && !names.length && !namesRear && requestedWalls.length === 1) cavitySide = requestedWalls[0];
    }
    return {
      observation: observation.profile === "recess-wall"
        ? { ...observation, name: observedWallLabel(observation.name, focus) }
        : observation,
      index, side: requestedRibSide(observation.name), scopedWall, cavitySide,
      bracketKinds: seatScope && isBadgeSeatTarget(observation.name) ? [] :
        namedBracketKinds(observation.name, !seatScope && (requestedBrackets.has("upper") || excludedBrackets.has("upper"))),
    };
  });
  const bracketMatches: MatchedRelief[] = [];
  const confirmedBrackets: { relief: PreparedBracketRelief; identities: ReadonlySet<string> }[] = [];
  const covered = new Set<number>();
  const chinName = language === "zh" ? "白色下颌折缘" : "White chin rim";
  async function observeMarkedChin(relief: PreparedBracketRelief) {
    const prompt = language === "zh"
      ? "只识别深色饰条紧下方完整可见的白色下颌折缘。核对蓝色细圆圈中心露出的原图材料。如果圆心在该实体面上，报告该实体名称和圆心坐标。如果中心是相邻黑条、白壳、阴影、背景或无法判断，返回空结果。"
      : "Identify only the complete visible white chin rim immediately below the dark trim. Check the material visible at the center of the thin blue ring. If that center is on the requested surface, report its name and the center coordinates. Return no observations if it is on nearby trim, shell, shadow, background, or uncertain.";
    for (const source of [...relief.sources.values()].filter(source => source.verifiedAnchor).slice(0, 2)) {
      if (!active()) return null;
      const original = references[source.image - 1];
      if (!original || original.view === "back") continue;
      const crop = await markChinAnchor(original.dataUrl, source);
      const center = crop?.intoCrop(source.point);
      if (!crop || !center || !active()) continue;
      const hits = await invoke<Observation[]>("observe_semantic_reliefs", { config, targetDataUrl, language, focus: prompt,
        references: [{ ...original, dataUrl: crop.dataUrl }] }).catch(() => []);
      for (const hit of hits) {
        if (hit.image !== 1 || !["panel", "strip"].includes(hit.profile) || !lowerBracket.test(hit.name) ||
            /黑色|深色|\b(?:dark|black|visor)\b/i.test(hit.name) ||
            Math.hypot(hit.point[0] - center[0], hit.point[1] - center[1]) > .125) continue;
        const point = crop.intoOriginal(hit.point);
        if (point && bracketSourceFor(relief, source.image, point) && active()) return {
          index: jobs.length, source, observation: { ...hit, name: chinName, focus, image: source.image, point },
        };
      }
    }
    return null;
  }
  for (const relief of seatScope ? [] : brackets) {
    if (!active()) return [];
    if ((onlyBracket && relief.kind !== onlyBracket) || (relief.kind && excludedBrackets.has(relief.kind))) continue;
    const requiresNamedEvidence = relief.kind && requiredBrackets.has(relief.kind);
    const belongsToBracket = (kinds: BracketKind[]) => !requiresNamedEvidence ||
      kinds.length === 1 && kinds[0] === relief.kind;
    const scoped = jobs.flatMap(({ observation, index, side, scopedWall, bracketKinds }) => {
      if (side || scopedWall || covered.has(index) || !["panel", "strip"].includes(observation.profile)) return [];
      if (isExcludedBracket(bracketKinds) || !belongsToBracket(bracketKinds) ||
          bracketKinds.some(kind => requestedBrackets.has(kind) && kind !== relief.kind)) return [];
      const source = bracketSourceFor(relief, observation.image, observation.point);
      return source ? [{ observation, source, index }] : [];
    });
    const recovered = !scoped.length && onlyBracket === "lower" && hasChinAnchor
      ? await observeMarkedChin(relief) : null;
    if (recovered) scoped.push(recovered);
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
      belongsToBracket(job.bracketKinds) && !isExcludedBracket(job.bracketKinds) &&
      (directlySupported.has(job.index) || (job.observation.targetPoint &&
        candidateDistance(job.observation.targetPoint, relief.proposal.bbox) <= tolerance)));
    const names = [...new Set(neighbors.map(item => item.observation.name))];
    const joined = names.join(" / ");
    const connectedName = language === "zh" ? "请求的完整连续模塑表面" : "Requested complete connected molded surface";
    const displayName = onlyBracket === "lower" ? chinName : names.length > 1 && Array.from(joined).length <= 42 ? joined :
      names.length > 1 || scope.full ? connectedName : observation.name;
    const name = relief.kind === "lower" ? observation.name : scope.full ? connectedName : displayName;
    const scopedObservation = { ...observation, name, profile: "panel", point: source.point };
    const ranked = rankReliefOptions(model.proposals, scopedObservation.profile, observation.targetPoint).slice(0, 2);
    const proof = { relief, source, observed: observation.point, cropRetry: { used: false }, exact: !!recovered };
    let match = await select(scopedObservation, index, undefined, { ...proof, alternatives: ranked }).catch(() => null);
    if (!match && scope.full && active() && !recovered) {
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
      for (const { observation: related, index: relatedIndex, side, bracketKinds } of jobs) {
        if (side || !["panel", "strip"].includes(related.profile) ||
            related.image !== source.image || supportsDifferentPart(related) || !belongsToBracket(bracketKinds)) continue;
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
  // A complete named region on recognized locked geometry needs its own source and atlas checks.
  const excludeRibLandmark = (observation: Observation) => explicitRibs && (
    rearShieldLabel.test(scope.excluded) && isRearShield(observation) ||
    observation.profile === "slot" && rearSlotLabel.test(scope.excluded) && rearSlotLabel.test(observation.name)
  );
  const ordinaryJobs = onlyBracket ? [] : jobs.filter(job => !isExcludedBracket(job.bracketKinds) &&
    !excludeRibLandmark(job.observation) &&
    !(excludesRearTriangle &&
      job.observation.profile === "triangle" && invertedTriangleLabel.test(job.observation.name)) &&
    !(seatScope && job.bracketKinds.includes("upper")) &&
    !job.bracketKinds.some(kind => requiredBrackets.has(kind)));
  const ordinarySelections = ordinaryJobs.filter(job => !job.side && !job.scopedWall && !covered.has(job.index));
  const hosts = input.cavityHosts ?? [];
  const wallGroups = new Map<string, typeof ordinarySelections>();
  const toward = model.raster.towardCamera;
  const span = toward ? Math.hypot(toward[0], toward[1]) : 0;
  const alignedSources = model.cavity && !requestsRear && !requestedWalls.length &&
    references.length > 1 && hosts.length && toward && span >= .35 &&
    ordinarySelections.some(({ observation }) => observation.profile === "recess-wall")
    ? input.viewpoints?.filter(({ image, towardCamera: [x, y] }) =>
      references[image - 1] && hosts.some(host => host.image === image) &&
      (toward[0] * x + toward[1] * y) / (span * Math.hypot(x, y)) >= .94)
    : undefined;
  const recoveryView = alignedSources?.length === 1 ? alignedSources[0] : undefined;
  let recoveryObservations: Promise<Observation[]> | undefined;
  const selectedWallSurfaces = new Set<number>();
  async function selectRegisteredCandidate(observation: Observation, view: RegisteredAssemblyView, index: number) {
    const proposal = await wallAtRegisteredTarget(observation, view, null);
    if (!proposal || !active()) return undefined;
    if (selectedWallSurfaces.has(proposal.id)) return null;
    selectedWallSurfaces.add(proposal.id);
    const result = await select(observation, index, proposal);
    return result && { ...result, registeredWall: true };
  }
  async function selectRegisteredWall(view: RegisteredAssemblyView, reports: typeof ordinarySelections) {
    const { observation, index } = reports[0];
    const image = view.image;
    for (const report of reports) {
      if (!active()) return null;
      if (report.observation.image !== image) continue;
      const confirmed = await selectRegisteredCandidate(report.observation, view, index);
      if (confirmed !== undefined) return confirmed;
    }
    if (!active()) return null;
    const reference = references[image - 1];
    // Keep the new photo point in its own image. A registered host can still lack a visible wall.
    recoveryObservations ??= invoke<Observation[]>("observe_semantic_reliefs", {
      config, references: [reference], targetDataUrl, focus, language,
    });
    const identity = reliefIdentity(observation.name);
    for (const hit of await recoveryObservations) {
      if (!active()) return null;
      if (hit.image !== 1 || hit.profile !== "recess-wall") continue;
      const name = observedWallLabel(hit.name, focus);
      const alternative = reliefIdentity(name);
      if (!identity || !alternative || (!identity.includes(alternative) && !alternative.includes(identity))) continue;
      const result = await selectRegisteredCandidate({ ...hit, image, name }, view, index);
      if (result !== undefined) return result;
    }
    return null;
  }
  const ordinaryRequests = ordinarySelections.flatMap(job => {
    if (!recoveryView || job.observation.profile !== "recess-wall") return [select(job.observation, job.index)];
    // A broad request can produce several synonymous guesses for one physical wall.
    const identity = reliefIdentity(job.observation.name);
    const group = wallGroups.get(identity) ?? [];
    group.push(job);
    wallGroups.set(identity, group);
    return [];
  });
  const registeredRequests = recoveryView
    ? [...wallGroups.values()].map(group => selectRegisteredWall(recoveryView, group)) : [];
  const mapped = await Promise.allSettled([...ordinaryRequests, ...registeredRequests]);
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
  const verifySlot = rearRibScope ? input.verifyRearSlotSource : undefined;
  const verifiedSlots = new Map<string, Map<number, Point>>();
  const slotChecks = new Map<string, Promise<{ point: Point } | null>>();
  const slotKey = ({ candidate }: MatchedRelief) => [...candidate.faceIndices].sort((a,b) => a-b).join(",");
  function rearSlotReference(image: number) {
    const reference = references[image - 1];
    const direction = input.viewpoints?.find(view => view.image === image)?.towardCamera;
    const toward = model.raster.towardCamera;
    if (!reference || reference.view === "front" || !direction || !toward) return null;
    const alignment = (toward[0] * direction[0] + toward[1] * direction[1]) /
      (Math.hypot(toward[0], toward[1]) * Math.hypot(...direction));
    return alignment >= .85 ? reference : null;
  }
  async function bindFrameSlot(frame: NonNullable<ReturnType<typeof ribFrame>>, image: number) {
    if (!verifySlot) return frame;
    const { slot, source, shieldHint } = frame;
    const reference = rearSlotReference(image);
    if (!slot.sourceHint || !reference) return null;
    // The chooser can select the right mesh while its photo click drifts off the shield.
    for (const panel of new Set([source.lower, shieldHint])) {
      if (!panel || !isAlignedPhotoFrame({ upper: slot.sourceHint, lower: panel })) continue;
      const key = [image, ...slot.sourceHint, ...panel].join(",");
      const pending = slotChecks.get(key) ?? findRearSlotPhotoEvidence(reference.dataUrl, {
        hint: slot.sourceHint, panel,
      }, verifySlot).catch(() => null);
      slotChecks.set(key, pending);
      const measured = await pending;
      if (!active()) return null;
      if (!measured) continue;
      const measuredFrame = { upper: measured.point, lower: panel };
      if (!isAlignedPhotoFrame(measuredFrame)) continue;
      const faces = slotKey(slot);
      const sources = verifiedSlots.get(faces) ?? new Map<number, Point>();
      sources.set(image, measured.point);
      verifiedSlots.set(faces, sources);
      return { ...frame, source: measuredFrame };
    }
    return null;
  }
  const recoveredFrames = new Map<number, Promise<ReturnType<typeof ribFrame>>>();
  async function recoverRibFrame(image: number) {
    const reference = references[image - 1];
    if (!active() || !reference || reference.view === "front") return null;
    const observationArgs = { config, references: [reference], targetDataUrl, language };
    const landmarks = language === "zh"
      ? "核对背面中央的两个实体定位点。分别命名为横向凹槽槽底和中央盾形凸台。槽底是细长凹槽的实体底面，凸台是凹槽正下方的完整盾形板。略过无法辨认的定位点及其他表面。"
      : "Verify two solid landmarks on the rear. Name the horizontal slot floor and the central shield. The floor is the solid bottom of the narrow slot. The shield is the raised panel directly below it. Omit either landmark if obscured and skip all other surfaces.";
    const located = await invoke<Observation[]>("observe_semantic_reliefs", { ...observationArgs, focus: landmarks });
    if (!active()) return null;
    const anchors = located.filter(hit => hit.image === 1);
    const isNamedSlot = (hit: Observation) => hit.image === 1 && hit.profile === "slot" && rearSlotLabel.test(hit.name);
    const isNamedShield = (hit: Observation) => hit.image === 1 && isRearShield(hit);
    const slots = anchors.filter(isNamedSlot);
    const shields = anchors.filter(isNamedShield);
    const existing = support.filter(hit => hit.profile === "slot" && hit.candidate.evidence.image === image);
    const reusedSlot = verifySlot && existing.length === 1 ? existing[0] : null;
    const slotFocus = language === "zh"
      ? "只识别白色盒身背面中央细长横向凹槽的实体槽底。将坐标放在凹下的底面。看不到槽底时省略。"
      : "Verify only the solid floor of the narrow horizontal slot in the middle of the rear face. Give a point inside its recessed floor. Omit it if obscured.";
    const shieldFocus = language === "zh"
      ? "核对背面中央盾形凸台。只报告细槽下方完整可见的白色盾形凸台，坐标应在凸台实体内部。看不清时省略。"
      : "Verify only the raised shield in the middle of the rear face. Give a point within the solid white shield immediately below the narrow slot. Omit it if obscured.";
    async function uniqueAnchor(hits: Observation[], singleFocus: string, isNamed: (hit: Observation) => boolean) {
      // The joint request can omit a visible landmark. A focused retry still needs the same optical and geometry checks.
      const retry = !hits.length && !!verifySlot && active();
      const options = retry ? (await invoke<Observation[]>("observe_semantic_reliefs", {
        ...observationArgs, focus: singleFocus,
      })).filter(isNamed) : hits;
      return options.length === 1 ? { ...options[0], image, focus: retry ? singleFocus : landmarks } : null;
    }
    const [slot, shield] = await Promise.all([
      reusedSlot ? null : uniqueAnchor(slots, slotFocus, isNamedSlot),
      uniqueAnchor(shields, shieldFocus, isNamedShield),
    ]);
    if (!active() || !shield) return null;
    let privateSlot: { observation: Observation; floor: SemanticReliefProposal } | null = null;
    if (!slot && !reusedSlot && !slots.length && verifySlot && rearSlotLabel.test(scope.excluded) && rearSlotReference(image)) {
      const left = jobs.filter(job => job.side === "left" && job.observation.image === image);
      const right = jobs.filter(job => job.side === "right" && job.observation.image === image);
      const floors = rankReliefOptions(ordinaryProposals, "slot", null);
      if (left.length === 1 && right.length === 1 && floors.length === 1) {
        const proof = await findRearSlotPhotoEvidence(reference.dataUrl, {
          panel: shield.point, ribs: { left: left[0].observation.point, right: right[0].observation.point },
        }, verifySlot).catch(() => null);
        if (proof && active()) privateSlot = { floor: floors[0], observation: {
          name: language === "zh" ? "横向凹槽槽底" : "Rear horizontal slot floor", profile: "slot",
          image, point: proof.point, targetPoint: floors[0].point, focus: landmarks,
        } };
      }
    }
    const upper = slot?.point ?? reusedSlot?.sourceHint ?? privateSlot?.observation.point;
    const alternate = reusedSlot && slots.length === 1 ? slots[0].point : null;
    const aligned = upper && isAlignedPhotoFrame({ upper, lower: shield.point });
    const alternateAligned = alternate && isAlignedPhotoFrame({ upper: alternate, lower: shield.point });
    if (!aligned && !alternateAligned) return null;
    const matched = await Promise.all([
      slot ? select(slot, 0) : privateSlot ? select(privateSlot.observation, 0, privateSlot.floor) : reusedSlot,
      select(shield, 1),
    ]);
    const frame = ribFrame(matched.flatMap(result => result ? [result] : []), image, model.raster);
    if (!frame) return null;
    if (privateSlot) return { ...frame, source: { upper: privateSlot.observation.point, lower: shield.point } };
    if (!verifySlot) return isAlignedPhotoFrame(frame.source) ? frame : null;
    const measured = aligned ? await bindFrameSlot(frame, image) : null;
    // The locked floor can be right even if the first observation lands near its end.
    return measured ?? (alternateAligned ? bindFrameSlot({ ...frame,
      slot: { ...frame.slot, sourceHint: alternate },
    }, image) : null);
  }
  const groupJobs = new Map<string, Promise<SemanticReliefRibGroup[]>>();
  const grouped = await Promise.allSettled(ordinaryJobs.map(async ({ observation, index, side }) => {
    if (!side || !model.ribGroups || !active()) return null;
    const { image } = observation;
    const sourceView = input.viewpoints?.find(item => item.image === image);
    const toward = model.raster.towardCamera;
    if (!sourceView || !toward || isOppositeAssemblyView(toward, sourceView.towardCamera)) return null;
    const reference = references[image - 1];
    if (!reference) return null;
    const findPhoto = async (frame: NonNullable<ReturnType<typeof ribFrame>>) => {
      const photo = await findSemanticReliefRibPhotoEvidence(reference.dataUrl, {
        side, parity: "direct", frame: frame.source, hint: observation.point,
        ...(verifySlot ? { allowExtendedWindow: true } : {}),
      });
      return photo && active() && supportsRibSide(photo.point, side, frame.source) ? photo : null;
    };
    let frame = ribFrame(support, image, model.raster);
    if (frame) frame = await bindFrameSlot(frame, image);
    let photo = frame ? await findPhoto(frame) : null;
    if (!photo && explicitRibs && active()) {
      // The slot and shield can establish the frame even when the user has excluded them from the partition.
      const pending = recoveredFrames.get(image) ?? recoverRibFrame(image).catch(() => null);
      recoveredFrames.set(image, pending);
      const recovered = await pending;
      if (recovered && active()) {
        frame = recovered;
        photo = await findPhoto(recovered);
      }
    }
    if (!frame || !photo || !active()) return null;
    const geometryKey = [image, ...frame.model.upper, ...frame.model.lower].join(",");
    const pending = groupJobs.get(geometryKey) ?? model.ribGroups(frame.model, active);
    groupJobs.set(geometryKey, pending);
    const group = bindSemanticReliefRibGroup(await pending, {
      side, parity: "direct", sourceTowardCamera: sourceView.towardCamera, targetTowardCamera: toward,
    });
    if (!group || !active()) return null;
    const faceIndices = group.faceIndices.filter(face => !frame.reserved.has(face));
    if (!faceIndices.length) return null;
    const selected = await select({ ...observation, point: photo.point, profile: "rib-group" }, index, { ...group, faceIndices });
    if (!selected) return null;
    // The provider can veto the group; the measured rib controls the displayed photo point.
    return { ...selected, candidate: { ...selected.candidate,
      evidence: { image: observation.image, point: photo.point } } };
  }));
  if (!active()) return [];
  const cavityModel = model.cavity;
  const explicit = ordinaryJobs.filter(job => job.cavitySide && input.directImageSlots?.includes(job.observation.image));
  const sideChoices: { observation: Observation; index: number; proposal: SemanticReliefProposal; widerRetry?: true }[] = [];
  const registeredHosts = (input.cavityHosts ?? []).filter(host => input.directImageSlots?.includes(host.image));
  if (cavityModel && (explicit.length || verifySingleSide || (verifyRearSource || broadWall) && registeredHosts.length) && active()) {
    const cavity = await findUniqueCavity(model, input.partIds, active);
    if (cavity && active()) {
      const { walls, ownerFaces } = cavity;
      const [x, y] = walls.axes.inward;
      const forwardHosts = registeredHosts.filter(host => {
        const view = input.viewpoints?.find(viewpoint => viewpoint.image === host.image)?.towardCamera;
        return view && x * view[0] + y * view[1] >= .94 &&
          ownerFaces.length === host.end - host.start && ownerFaces.every(face => face >= host.start && face < host.end);
      });
      const rear = verifyRearSource && chooseCavityRearProposal(walls.rear, model.proposals, model.raster);
      if (rear && verifyRearSource) for (const host of forwardHosts) {
        if (!active()) return [];
        const reference = references[host.image - 1];
        if (!reference) continue;
        const proof = await findCavityRearPhotoEvidence(reference.dataUrl, {
          rearPoint: host.point, mesh: cavityModel.mesh, walls, ownerFaces,
        }, verifyRearSource).catch(() => null);
        if (!proof || !active()) continue;
        sideChoices.push({
          index: jobs.length, proposal: rear, widerRetry: true,
          observation: {
            name: language === "zh" ? "凹腔后内壁" : "Rear inner wall",
            profile: "recess-wall", focus, image: host.image, point: proof.point, targetPoint: rear.point,
          },
        });
        break;
      }
      for (const side of requestedWalls) {
        if (!active()) return [];
        const visible = prepareVisibleCavitySide(walls[side], model.raster, side === "left" ? 701 : 702);
        if (!visible) continue;
        const name = language === "zh" ? (side === "left" ? "凹腔左侧内壁" : "凹腔右侧内壁") :
          (side === "left" ? "Left inner wall" : "Right inner wall");
        const geometry = { side, parity: "direct" as const, mesh: cavityModel.mesh, walls, ownerFaces };
        const before = sideChoices.length;
        for (const { cavitySide, observation, index } of explicit) {
          if (!active()) return [];
          const reference = references[observation.image - 1];
          if (cavitySide !== side || !reference) continue;
          const proof = await findCavitySidePhotoEvidence(reference.dataUrl, { ...geometry, host: { point: observation.point } });
          if (proof && active()) sideChoices.push({
            observation: { ...observation, name, profile: "recess-wall", point: proof.point },
            index, proposal: visible,
          });
        }
        if (sideChoices.length > before) continue;
        const calibration = broadWall && forwardHosts.find(host => host.color);
        const color = calibration ? calibration.color : undefined;
        if (!color && !verifySingleSide) continue;
        const views = color ? (input.directImageSlots ?? []).filter(image =>
          !forwardHosts.some(host => host.image === image)) : [1];
        for (const image of views) {
          if (!active()) return [];
          const reference = references[image - 1];
          if (!reference) continue;
          // A hue only locates the host. Unanchored fits also need a local archive match.
          const proof = await findCavitySidePhotoEvidence(reference.dataUrl,
            { ...geometry, host: color ? { color } : "detect" }, verifySingleSide);
          if (!proof || !active()) continue;
          sideChoices.push({
            observation: { name, profile: "recess-wall", focus, image, point: proof.point, targetPoint: visible.point },
            index: jobs.length + (side === "left" ? 1 : 2), proposal: visible, widerRetry: true,
          });
          break;
        }
      }
    }
  }
  if (!active()) return [];
  const sided = await Promise.allSettled(sideChoices.map(async ({ observation, index, proposal, widerRetry }) => {
    const first = await select(observation, index, proposal);
    // The source and mesh already agree. A wider crop gives the provider more context for the same faces.
    const selected = first ?? (widerRetry && active() ? await select(observation, index, proposal, undefined, true) : null);
    return selected && { ...selected, candidate: {
      ...selected.candidate, evidence: { image: observation.image, point: observation.point },
    } };
  }));
  if (!active()) return [];
  const verifiedSupport = support.flatMap(match => {
    if (!verifySlot || match.profile !== "slot") return [match];
    const sources = verifiedSlots.get(slotKey(match));
    if (!sources) return [];
    const original = match.candidate.evidence.image;
    const image = sources.has(original) ? original : Math.min(...sources.keys());
    const point = sources.get(image)!;
    return [{ ...match, candidate: { ...match.candidate, evidence: { image, point } } }];
  });
  const candidates = selectReliefDefaults([...verifiedSupport, ...fulfilled(grouped), ...fulfilled(sided)]);
  const failure = [...mapped, ...grouped, ...sided].find(result => result.status === "rejected");
  if (!candidates.length && failure?.status === "rejected") throw failure.reason;
  return candidates;
}
