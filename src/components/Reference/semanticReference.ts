import { figureColors } from "./figureColors";
import type { BracketReliefProof } from "./semanticReliefBracket";
import { invoke } from "@tauri-apps/api/core";
import { inside, isSimple, type Point } from "./referenceGeometry";
import type { VisionConfig, VisionReference } from "./vision";

export type SemanticKind = "part" | "material" | "detail";
export interface SemanticRegion {
  name: string;
  kind: SemanticKind;
  color: string | null;
  evidence: { image: number; point: Point };
  partIds: number[];
  contour: Point[];
  anchor: Point | null;
  projection?: "registered-detail";
}
export interface SemanticAnalysis {
  subject: string;
  category: string;
  message: string;
  regions: SemanticRegion[];
  duplicateRegions: SemanticRegion[];
  rejected: number;
}
export interface SemanticCandidate extends SemanticRegion {
  id: string;
  accepted: boolean;
  faceIndices: number[];
  structural?: boolean;
  figurePart?: import("./figure").FigurePart;
  figureZone?: import("./figure").FigureZone;
  figureReview?: boolean;
  geometryRelief?: boolean;
  subdividesWholeParts?: boolean;
  lightPanel?: boolean;
  oppositeFaces?: number[];
  includeOpposite?: boolean;
}
interface SemanticTarget {
  parts: ReadonlyMap<number, number[]>;
  wholePartIds?: ReadonlySet<number>;
  selectContour: (contour: Point[], anchor: Point, partIds: number[], active?: () => boolean) => Promise<number[]>;
}

export function candidateHighlight(region: SemanticCandidate, index: number) {
  if (!region.figurePart) return semanticHighlight(index);
  // Keep the same class color across views, including separately selectable hands.
  return figureColors[region.figurePart];
}

const MAX_SEMANTIC_REGIONS = 24;
const kindSet = new Set<unknown>(["part", "material", "detail"]);
const candidateColors = ["#43b4ff", "#ffab4b", "#ed79c4", "#4ed39e", "#c293ff", "#e8d364"];
export const semanticHighlight = (index: number) => candidateColors[index % candidateColors.length];

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw Error("Invalid semantic result / 语义结果格式无效");
  return value as Record<string, unknown>;
}
function text(value: unknown, limit: number): string {
  if (typeof value !== "string" || Array.from(value).length > limit)
    throw Error("Invalid semantic description / 语义描述无效");
  return value.trim();
}
function point(value: unknown): Point {
  if (!Array.isArray(value) || value.length !== 2 ||
      value.some(x => typeof x !== "number" || !Number.isFinite(x) || x < 0 || x > 1))
    throw Error("Invalid reference coordinates / 参考图坐标无效");
  return [value[0], value[1]];
}
function parseRegion(value: unknown, partIds: ReadonlySet<number>, referenceCount: number): SemanticRegion {
  const p = record(value);
  const name = text(p.name, 64);
  if (!name || !kindSet.has(p.kind)) throw Error("Invalid semantic region / 语义分区无效");

  const evidence = record(p.evidence);
  const image = evidence.image;
  if (typeof image !== "number" || !Number.isInteger(image) || image < 1 || image > referenceCount)
    throw Error("Unknown reference image / 参考图编号不存在");
  const color = p.color == null ? null : text(p.color, 7);
  if (color !== null && !/^#[0-9a-f]{6}$/i.test(color))
    throw Error("Invalid reference color / 参考色无效");

  if (!Array.isArray(p.partIds) || p.partIds.length > 24 ||
      p.partIds.some(id => !Number.isInteger(id) || !partIds.has(id)))
    throw Error("Unknown model part / 白模零件编号不存在");
  if (!Array.isArray(p.contour) || p.contour.length > 96)
    throw Error("Invalid model contour / 白模轮廓无效");
  const contour = p.contour.map(point);
  const anchor = p.anchor == null ? null : point(p.anchor);
  const registered = p.projection === "registered-detail" && p.kind !== "part" &&
    color !== null && p.partIds.length === 1 && !contour.length && anchor === null;
  if (!registered && (contour.length ? !anchor || !isSimple(contour) || !inside(anchor, contour) : !p.partIds.length || p.kind === "detail"))
    throw Error("Unresolved model region / 白模分区无法定位");

  return { name, kind: p.kind as SemanticKind, color,
    evidence: { image, point: point(evidence.point) },
    partIds: [...new Set<number>(p.partIds)], contour, anchor,
    ...(registered ? { projection: "registered-detail" as const } : {}) };
}

export function parseSemanticAnalysis(value: unknown, partIds: ReadonlySet<number>, referenceCount: number): SemanticAnalysis {
  const raw = record(value);
  if (!Array.isArray(raw.regions) || raw.regions.length > MAX_SEMANTIC_REGIONS)
    throw Error("Invalid number of semantic regions / 语义分区数量无效");
  const nativeRejected = raw.rejected;
  if (nativeRejected !== undefined && (typeof nativeRejected !== "number" || !Number.isInteger(nativeRejected) ||
      nativeRejected < 0 || nativeRejected + raw.regions.length > MAX_SEMANTIC_REGIONS))
    throw Error("Invalid number of discarded regions / 已略过的分区数量无效");
  const regions: SemanticRegion[] = [];
  const duplicateRegions: SemanticRegion[] = [];
  const names = new Set<string>();
  for (const candidate of raw.regions) {
    try {
      const region = parseRegion(candidate, partIds, referenceCount);
      const key = region.name.toLowerCase();
      if (names.has(key)) {
        duplicateRegions.push(region);
        continue;
      }
      names.add(key);
      regions.push(region);
    } catch {
      // An unresolved suggestion must not prevent a different part from being reviewed.
    }
  }
  return {
    subject: text(raw.subject, 120),
    category: text(raw.category, 64),
    message: text(raw.message, 1200),
    regions,
    duplicateRegions,
    rejected: (nativeRejected ?? 0) + raw.regions.length - regions.length,
  };
}

export async function analyzeSemanticReference(
  config: VisionConfig,
  references: VisionReference[],
  targetDataUrl: string,
  partIds: number[],
  language: string,
  focus: string,
  shapeGuide?: string,
  assemblyContext = false,
  wholePartIds?: ReadonlySet<number>,
): Promise<SemanticAnalysis> {
  const result = await invoke("analyze_semantic_reference", {
    config, references, targetDataUrl, partIds, language, focus, shapeGuide,
    ...(assemblyContext ? { assemblyContext } : {}),
    ...(wholePartIds ? { wholePartIds: [...wholePartIds] } : {}),
  });
  return parseSemanticAnalysis(result, new Set(partIds), references.length);
}

interface AssemblyFaceRange {
  start: number;
  end: number;
}

interface RegisteredAssemblyRange extends AssemblyFaceRange {
  images: number[];
}

interface RegisteredAssemblyWitness extends AssemblyFaceRange {
  image: number;
  point: Point;
  color: string;
  confidence: number;
  compactBounds?: [number, number, number, number];
  recessedTop?: true;
  sourceRegion?: { size: [number, number]; bounds: [number, number, number, number]; mask: string };
}

export interface RegisteredAssemblyView {
  image: number;
  towardCamera: Point;
}

interface RegisteredAssemblyProof {
  witnesses: RegisteredAssemblyWitness[];
  viewpoints: RegisteredAssemblyView[];
  compactRanges?: RegisteredAssemblyRange[];
  sideRanges?: RegisteredAssemblyRange[];
  bracketReliefs?: BracketReliefProof[];
  directImageSlots?: number[];
}

export interface LockedAssemblyCamera {
  clipFromWorld: readonly number[];
  width: number;
  height: number;
}

function wholePartInRange(
  target: Pick<SemanticTarget, "parts" | "wholePartIds">, { start, end }: AssemblyFaceRange,
): number | undefined {
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start) return undefined;
  const matches = [...target.parts].filter(([id, faces]) =>
    target.wholePartIds?.has(id) && faces.length === end - start &&
    faces.every(face => Number.isInteger(face) && start <= face && face < end) &&
    new Set(faces).size === faces.length);
  return matches.length === 1 ? matches[0][0] : undefined;
}

const wholeClaim = (region: SemanticRegion) =>
  region.kind !== "detail" && !region.projection && !region.contour.length;

export function readRegisteredAssembly(
  tabId: number, revision: number, images: string[], camera?: LockedAssemblyCamera, localRelief?: boolean,
  certifyDirectOrigins?: boolean,
) {
  return invoke<RegisteredAssemblyProof>("register_assembly_reference", {
    tabId, revision, images, ...(camera ? { camera } : {}), ...(localRelief ? { localRelief } : {}),
    ...(certifyDirectOrigins ? { certifyDirectOrigins } : {}),
  });
}

// Allow a small channel spread from lighting and JPEG encoding on a neutral surface.
const CHROMATIC_CHANNEL_GAP = 28;
const hexLevels = (color: string) => [1, 3, 5].map(offset => Number.parseInt(color.slice(offset, offset + 2), 16));
const CHROMATIC_LABEL = /红色|橙色|黄色|绿色|蓝色|紫色|粉色|棕色|\b(?:red|orange|yellow|green|blue|purple|pink|brown)\b/i;
const GREEN_LABEL = /绿色|\bgreen\b/i;

function chromaticHex(color: string): boolean {
  const levels = hexLevels(color);
  return Math.max(...levels) - Math.min(...levels) >= CHROMATIC_CHANNEL_GAP;
}

function verifiedGreen(color: string): boolean {
  const [red, green, blue] = hexLevels(color);
  return green - Math.max(red, blue) >= CHROMATIC_CHANNEL_GAP;
}

function verifiedCompactColor(
  witness: RegisteredAssemblyWitness, bounds: NonNullable<RegisteredAssemblyWitness["compactBounds"]>,
): "green" | undefined {
  const [left, top, right, bottom] = bounds;
  const [x, y] = witness.point;
  if (!(0 <= left && left <= x && x <= right && right <= 1 && left < right &&
        0 <= top && top <= y && y <= bottom && bottom <= 1 && top < bottom)) return;
  if (verifiedGreen(witness.color)) return "green";
}

function verifiedYellow(color: string): boolean {
  const [red, green, blue] = hexLevels(color);
  const span = red - blue;
  return span >= CHROMATIC_CHANNEL_GAP && blue <= green && green <= red &&
    (green - blue) / span >= .57;
}

function namesRecessedCover(name: string): boolean {
  return /盒盖|顶盖|盖板|\b(?:lid|top cover)\b/i.test(name) &&
    /顶|肋|凹槽|带槽|开槽|格栅|\b(?:top|rib(?:s|bed)|groov(?:ed|es)|recess(?:ed)?|slotted)\b/i.test(name) &&
    !/红色|绿色|蓝色|白色|黑色|\b(?:red|green|blue|white|black)\b/i.test(name);
}

function reviewedPointIsInsideMaterial(
  region: Pick<SemanticRegion, "color" | "evidence">, witness: RegisteredAssemblyWitness,
): boolean {
  const source = witness.sourceRegion;
  if (!source || !region.color || region.evidence.image !== witness.image) return false;
  const [width, height] = source.size;
  const [left, top, columns, rows] = source.bounds;
  if (![width, height, left, top, columns, rows].every(Number.isInteger) ||
      width < 3 || height < 3 || width > 640 || height > 640 ||
      left < 0 || top < 0 || columns < 3 || rows < 3 || left + columns > width || top + rows > height) return false;
  const [u, v] = region.evidence.point;
  const x = Math.round(u * (width - 1)) - left, y = Math.round(v * (height - 1)) - top;
  if (!(x >= 1 && y >= 1 && x < columns - 1 && y < rows - 1)) return false;
  const bytes = Math.ceil(columns * rows / 8);
  if (source.mask.length !== 4 * Math.ceil(bytes / 3)) return false;
  let bits: string;
  try {
    bits = atob(source.mask);
  } catch {
    return false;
  }
  if (bits.length !== bytes) return false;
  for (let row = y - 1; row <= y + 1; row++) {
    for (let column = x - 1; column <= x + 1; column++) {
      const bit = row * columns + column;
      if (!(bits.charCodeAt(bit >> 3) & (1 << (bit & 7)))) return false;
    }
  }
  return true;
}

function neutralDark(color: string | null): boolean {
  return color !== null && /^#[0-9a-f]{6}$/i.test(color) && Math.max(...hexLevels(color)) <= 66 && !chromaticHex(color);
}

function certifiedDarkSample(witness: RegisteredAssemblyWitness): boolean {
  return neutralDark(witness.color) && reviewedPointIsInsideMaterial({ color: witness.color, evidence: witness }, witness);
}

function darkWholePartLabel(name: string): string {
  return name.replace(/(面罩|护罩|外壳|盖板)的?(?:眼部|眼周|眼睛|眼眶)(?:区域|部分|涂装|装饰|图案)$/, "$1")
    .replace(/(面罩|护罩|外壳|盖板)(?:上|表面)的?.*(?:图案|涂装|贴花|条纹|标记)$/, "$1")
    .replace(/\b(faceplate|visor|shroud|shell)(?:['’]s)?\s+(?:eye|ocular)\s+(?:area|region|section)$/i, "$1");
}

function claimsWholeFacialFrame(region: SemanticRegion): boolean {
  return wholeClaim(region) && /(?:护目镜框|面罩(?:外)?框|\b(?:visor|goggles?|faceplate) frame)$/i.test(region.name);
}

function claimsWholeFaceplateDecal(region: SemanticRegion): boolean {
  return region.kind === "part" && wholeClaim(region) &&
    /(?:面罩.{0,12}(?:贴纸|贴花)|\b(?:visor|faceplate) (?:decal|sticker))$/i.test(region.name);
}

function namedDecorationHost(region: SemanticRegion): string | undefined {
  if (wholeClaim(region)) return;
  return region.name.match(/^(黑色(?:眼部|前脸|面部)?(?:面板|面罩))(?:上|表面)的.+(?:图案|涂装|装饰|贴花)$/)?.[1] ??
    region.name.match(/\b(?:pattern|paint|decoration|decal) on (?:the |a )?(black (?:eye panel|faceplate|visor))$/i)?.[1];
}

export function needsWholePanelShapeCheck(region: SemanticRegion): boolean {
  return claimsWholeFacialFrame(region) || claimsWholeFaceplateDecal(region) || namedDecorationHost(region) !== undefined;
}

const blackFaceplateName = (name: string) => /\p{Script=Han}/u.test(name) ? "黑色面罩" : "Black visor";

export async function recoverRegisteredWholeName(input: {
  config: VisionConfig;
  references: readonly VisionReference[];
  targetDataUrl: string;
  target: Pick<SemanticTarget, "parts" | "wholePartIds">;
  regions: readonly SemanticRegion[];
  witnesses: readonly RegisteredAssemblyWitness[];
  language: string;
  filledProfile?: boolean;
}): Promise<SemanticRegion | undefined> {
  const { config, references, targetDataUrl, target, witnesses, regions, language, filledProfile } = input;
  const partId = [...target.wholePartIds ?? []][0];
  if (target.wholePartIds?.size !== 1 || target.parts.size !== 1 ||
      regions.some(region => wholeClaim(region) && region.partIds.includes(partId))) return;
  const witness = [...witnesses].sort((a, b) => b.confidence - a.confidence).find(item => {
    return Number.isInteger(item.image) && !!references[item.image - 1] && Number.isFinite(item.confidence) &&
      wholePartInRange(target, item) === partId && certifiedDarkSample(item);
  });
  if (!witness) return;
  const whole = (name: string): SemanticRegion => ({
    name, kind: "part", color: witness.color, evidence: { image: witness.image, point: witness.point },
    partIds: [partId], contour: [], anchor: null,
  });
  if (filledProfile) {
    // An explicit visual description of the decorated host can name the same verified part.
    const hosts = new Set(regions.flatMap(region => {
      if (region.partIds.length !== 1 || region.partIds[0] !== partId || region.evidence.image !== witness.image) return [];
      const host = namedDecorationHost(region);
      return host ? [host] : [];
    }));
    if (hosts.size === 1) return whole([...hosts][0]);
  }
  const suggestion = await invoke<unknown>("name_registered_assembly_part", {
    config, reference: references[witness.image - 1], targetDataUrl, partId,
    sample: witness.point, color: witness.color, language,
  });
  if (suggestion === null) return;
  const response = record(suggestion);
  const name = text(response.name, 64);
  if (!name || CHROMATIC_LABEL.test(name) || /白色|\bwhite\b/i.test(name) ||
      /^(?:(?:黑色)?(?:装配)?(?:零件|部件)|(?:black )?(?:assembly )?(?:part|component))(?:\s*[0-9]+)?$/i.test(name)) return;
  const evidence = { image: witness.image, point: point(response.point) };
  if (!reviewedPointIsInsideMaterial({ evidence, color: witness.color }, witness)) return;
  return whole(name);
}

function compactLabelMaterialMatches(region: SemanticRegion, color: string): boolean {
  const text = region.name.toLowerCase();
  const neutral = /白色|黑色|灰色|\b(?:white|black|gr[ae]y)\b/.test(text);
  const chromatic = CHROMATIC_LABEL.test(text);
  const sampled = chromaticHex(color);
  if (neutral !== chromatic) return sampled === chromatic;
  return !region.color || chromaticHex(region.color) === sampled;
}

function nearbyCompactLabel(witness: RegisteredAssemblyWitness, bounds: NonNullable<RegisteredAssemblyWitness["compactBounds"]>, regions: SemanticRegion[]) {
  const [left, top, right, bottom] = bounds;
  const width = right - left;
  const height = bottom - top;
  if (width <= 0 || height <= 0) return undefined;
  return regions.map(region => {
    const [x, y] = region.evidence.point;
    const nearby = region.evidence.image === witness.image && compactLabelMaterialMatches(region, witness.color) &&
      Math.max(left - x, x - right) <= width / 2 && Math.max(top - y, y - bottom) <= height / 2;
    return { region, distance: nearby
      ? Math.hypot((x - witness.point[0]) / width, (y - witness.point[1]) / height) : Infinity };
  }).filter(label => Number.isFinite(label.distance)).sort((a, b) => a.distance - b.distance)[0]?.region;
}

export function mergeRegisteredAssembly(
  inputRegions: SemanticRegion[],
  witnesses: readonly RegisteredAssemblyWitness[],
  target: Pick<SemanticTarget, "parts" | "wholePartIds">,
  name: (part: number, description?: "green" | "recessed-yellow-top" | "registered-side") => string,
  referenceCount: number,
  compactRanges: readonly RegisteredAssemblyRange[] = [],
  duplicateRegions: readonly SemanticRegion[] = [],
  sideRanges: readonly RegisteredAssemblyRange[] = [],
  filledProfile = false,
): SemanticRegion[] {
  const { wholePartIds } = target;
  const regions = filledProfile && target.parts.size === 1 && wholePartIds?.size === 1
    ? inputRegions.map(region => region.partIds.length === 1 && wholePartIds.has(region.partIds[0]) &&
        neutralDark(region.color) && claimsWholeFaceplateDecal(region)
        ? { ...region, name: blackFaceplateName(region.name) } : region)
    : inputRegions;
  if (!wholePartIds || (!witnesses.length && !compactRanges.length && !sideRanges.length)) return regions;
  const partInRange = (range: AssemblyFaceRange) => wholePartInRange(target, range);
  const compactParts = new Map(compactRanges.map(range => [partInRange(range), range.images]));
  const sideParts = new Map(sideRanges.map(range => [partInRange(range), range.images]));
  const compactInPhoto = (id: number, image: number) => compactParts.get(id)?.includes(image);
  const sideInPhoto = (id: number, image: number) => sideParts.get(id)?.includes(image);
  // A locked compact shape identifies the mesh range, while the source must establish that piece independently.
  let output = regions.flatMap(region => {
    if (!wholeClaim(region)) return [region];
    const partIds = region.partIds.filter(id => !compactInPhoto(id, region.evidence.image) &&
      !sideInPhoto(id, region.evidence.image));
    if (!partIds.length) return [];
    return [partIds.length === region.partIds.length ? region : { ...region, partIds }];
  });
  const seen = new Set<number>();
  for (const witness of [...witnesses].sort((a, b) => b.confidence - a.confidence)) {
    const { image, color } = witness;
    if (!Number.isInteger(image) || image < 1 || image > referenceCount ||
        !/^#[0-9a-f]{6}$/i.test(color) || !Number.isFinite(witness.confidence) ||
        witness.point.length !== 2 || witness.point.some(x => !Number.isFinite(x) || x < 0 || x > 1)) continue;
    const id = partInRange(witness);
    if (id === undefined || seen.has(id)) continue;
    const evidence = { image, point: witness.point };
    if (sideInPhoto(id, image)) {
      if (witness.compactBounds) continue;
      output.push({ name: name(id, "registered-side"), kind: "part", color, evidence,
        partIds: [id], contour: [], anchor: null });
      seen.add(id);
      continue;
    }
    const authenticatedCompact = compactInPhoto(id, image);
    if (authenticatedCompact && !witness.compactBounds) continue;
    const coversWholePart = (region: SemanticRegion) => wholeClaim(region) && region.partIds.includes(id);
    const index = output.findIndex(region => coversWholePart(region) && region.partIds.length === 1);
    if (witness.compactBounds && !output.some(region => coversWholePart(region) && region.partIds.length > 1)) {
      const own = (region: SemanticRegion) => region.partIds.length === 1 && region.partIds[0] === id;
      const labelOptions = regions.filter(own);
      // A repeated label can point to the same feature more accurately without creating a second candidate.
      if (authenticatedCompact) labelOptions.push(...duplicateRegions.filter(region => own(region) && !region.projection));
      const label = nearbyCompactLabel(witness, witness.compactBounds, labelOptions);
      const sameLabel = (region: SemanticRegion) => region.name.toLowerCase() === label?.name.toLowerCase();
      output = output.filter(region => !(own(region) && (coversWholePart(region) || sameLabel(region))));
      const compactColor = authenticatedCompact ? verifiedCompactColor(witness, witness.compactBounds) : undefined;
      output.push({ name: label?.name ?? name(id, compactColor), kind: "part", color, evidence, partIds: [id], contour: [], anchor: null });
      seen.add(id);
      continue;
    }
    const recessedYellow = witness.recessedTop && verifiedYellow(color);
    if (index >= 0) {
      const candidate = output[index];
      const reviewed = reviewedPointIsInsideMaterial(candidate, witness);
      // A name borrowed from another color patch should not survive a registered green photo sample.
      const conflictingLabel = !reviewed && verifiedGreen(color)
        && CHROMATIC_LABEL.test(candidate.name) && !GREEN_LABEL.test(candidate.name);
      let label = candidate.name;
      if (recessedYellow && !namesRecessedCover(label)) label = name(id, "recessed-yellow-top");
      else if (conflictingLabel) label = name(id);
      // The broad dark component can include nearby shadows. Keep the measured sample for an isolated part.
      const preferMeasuredPoint = target.parts.size === 1 && certifiedDarkSample(witness);
      if (preferMeasuredPoint) {
        label = filledProfile && claimsWholeFacialFrame(candidate)
          ? blackFaceplateName(label)
          : darkWholePartLabel(label);
      }
      output[index] = { ...candidate, name: label, color, evidence: reviewed && !preferMeasuredPoint ? candidate.evidence : evidence };
    } else if (!output.some(coversWholePart)) {
      output.push({ name: name(id, recessedYellow ? "recessed-yellow-top" : undefined),
        kind: "part", color, evidence, partIds: [id], contour: [], anchor: null });
    }
    seen.add(id);
  }
  return output;
}

export function wholePartFaces(parts: SemanticTarget["parts"], partIds: number[]): number[] {
  if (partIds.length === 1) return parts.get(partIds[0]) ?? [];
  const faces: number[] = [];
  for (const id of partIds) for (const face of parts.get(id) ?? []) faces.push(face);
  return faces;
}

export async function bindSemanticRegions(
  regions: SemanticRegion[],
  target: SemanticTarget,
  active = () => true,
): Promise<SemanticCandidate[]> {
  const result: SemanticCandidate[] = [];
  const { wholePartIds } = target;
  for (const [index, region] of regions.entries()) {
    if (!active()) return [];
    const faceIndices = region.projection ? [] : region.contour.length && region.anchor
      ? await target.selectContour(region.contour, region.anchor, region.partIds, active)
      : wholePartIds && !region.partIds.every(id => wholePartIds.has(id))
        ? [] : wholePartFaces(target.parts, region.partIds);
    if (!active()) return [];
    result.push({ ...region, id: String(index), accepted: faceIndices.length > 0, faceIndices });
  }
  return result;
}

export function partitionSemanticCandidates(candidates: SemanticCandidate[]): SemanticCandidate[] {
  const items = candidates.map(item => item.accepted && item.includeOpposite && item.oppositeFaces?.length
    ? { ...item, faceIndices: [...item.faceIndices, ...item.oppositeFaces] } : item);
  const details = items.filter(item => item.accepted && (item.contour.length || item.geometryRelief) && item.faceIndices.length);
  if (!details.length) return items;
  return items.map(item => {
    if (!item.accepted || item.kind !== "part" || item.contour.length) return item;
    const faces = new Set(item.faceIndices);
    const assigned = new Set<number>();
    for (const detail of details) {
      if (detail.subdividesWholeParts) {
        for (const face of detail.faceIndices) if (faces.has(face)) assigned.add(face);
      } else if (detail.partIds.every(id => item.partIds.includes(id)) &&
          detail.faceIndices.every(face => faces.has(face))) {
        for (const face of detail.faceIndices) assigned.add(face);
      }
    }
    return assigned.size
      ? { ...item, faceIndices: item.faceIndices.filter(face => !assigned.has(face)) }
      : item;
  });
}
