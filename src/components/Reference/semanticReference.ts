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
  rejected: number;
}
export interface SemanticCandidate extends SemanticRegion {
  id: string;
  accepted: boolean;
  faceIndices: number[];
  geometryRelief?: boolean;
}
interface SemanticTarget {
  parts: ReadonlyMap<number, number[]>;
  wholePartIds?: ReadonlySet<number>;
  selectContour: (contour: Point[], anchor: Point, partIds: number[], active?: () => boolean) => Promise<number[]>;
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
  const names = new Set<string>();
  for (const candidate of raw.regions) {
    try {
      const region = parseRegion(candidate, partIds, referenceCount);
      const key = region.name.toLowerCase();
      if (names.has(key)) continue;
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

interface RegisteredAssemblyWitness {
  start: number;
  end: number;
  image: number;
  point: Point;
  color: string;
  confidence: number;
}

export interface RegisteredAssemblyView {
  image: number;
  towardCamera: Point;
}

interface RegisteredAssemblyProof {
  witnesses: RegisteredAssemblyWitness[];
  viewpoints: RegisteredAssemblyView[];
}

export function readRegisteredAssembly(tabId: number, revision: number, images: string[]) {
  return invoke<RegisteredAssemblyProof>("register_assembly_reference", { tabId, revision, images });
}

export function mergeRegisteredAssembly(
  regions: SemanticRegion[],
  witnesses: readonly RegisteredAssemblyWitness[],
  target: Pick<SemanticTarget, "parts" | "wholePartIds">,
  name: (part: number) => string,
  referenceCount: number,
): SemanticRegion[] {
  const { wholePartIds } = target;
  if (!wholePartIds || !witnesses.length) return regions;
  const output = [...regions];
  const seen = new Set<number>();
  for (const witness of [...witnesses].sort((a, b) => b.confidence - a.confidence)) {
    const { start, end, image, color } = witness;
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start ||
        !Number.isInteger(image) || image < 1 || image > referenceCount ||
        !/^#[0-9a-f]{6}$/i.test(color) || !Number.isFinite(witness.confidence) ||
        witness.point.length !== 2 || witness.point.some(x => !Number.isFinite(x) || x < 0 || x > 1)) continue;
    // Identity is the entire original range. A partial, occluded, or nearby part cannot inherit the witness.
    const parts = [...target.parts].filter(([id, faces]) =>
      wholePartIds.has(id) && faces.length === end - start &&
      faces.every(face => Number.isInteger(face) && start <= face && face < end) &&
      new Set(faces).size === faces.length);
    if (parts.length !== 1 || seen.has(parts[0][0])) continue;
    const id = parts[0][0];
    const coversWholePart = (region: SemanticRegion) =>
      region.kind !== "detail" && !region.projection && !region.contour.length && region.partIds.includes(id);
    const index = output.findIndex(region => coversWholePart(region) && region.partIds.length === 1);
    const evidence = { image, point: witness.point };
    if (index >= 0) {
      output[index] = { ...output[index], color, evidence };
    } else if (!output.some(coversWholePart)) {
      output.push({ name: name(id), kind: "part", color, evidence, partIds: [id], contour: [], anchor: null });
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

export function partitionSemanticCandidates(items: SemanticCandidate[]): SemanticCandidate[] {
  const details = items.filter(item => item.accepted && (item.contour.length || item.geometryRelief) && item.faceIndices.length);
  if (!details.length) return items;
  return items.map(item => {
    if (!item.accepted || item.kind !== "part" || item.contour.length) return item;
    const faces = new Set(item.faceIndices);
    const assigned = new Set<number>();
    for (const detail of details) {
      if (detail.partIds.every(id => item.partIds.includes(id)) &&
          detail.faceIndices.every(face => faces.has(face))) {
        for (const face of detail.faceIndices) assigned.add(face);
      }
    }
    return assigned.size
      ? { ...item, faceIndices: item.faceIndices.filter(face => !assigned.has(face)) }
      : item;
  });
}
