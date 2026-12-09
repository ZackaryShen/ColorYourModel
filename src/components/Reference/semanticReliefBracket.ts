import type { Point } from "./referenceGeometry";
import type { SemanticReliefProposal, SemanticReliefRaster } from "./semanticReliefGeometry";

interface BracketReliefSourceProof {
  image: number;
  point: Point;
  size: [width: number, height: number];
  bounds: [x: number, y: number, width: number, height: number];
  compatibleMask: string;
  verifiedAnchor?: boolean;
}

export interface BracketReliefProof {
  kind?: "upper" | "lower";
  faces: number[];
  sources: BracketReliefSourceProof[];
}

export interface BracketReliefSource extends Omit<BracketReliefSourceProof, "compatibleMask"> {
  bits: Uint8Array;
}

export interface PreparedBracketRelief {
  kind?: BracketReliefProof["kind"];
  partId: number;
  proposal: SemanticReliefProposal;
  sources: ReadonlyMap<number, BracketReliefSource>;
}

const MAX_SOURCE_SIDE = 650;
const MAX_NATIVE_FACES = 12_000;

function compatibleSourcePoint(source: BracketReliefSource, point: Point): boolean {
  const [u, v] = point;
  if (!Number.isFinite(u) || !Number.isFinite(v) || u < 0 || u > 1 || v < 0 || v > 1) return false;
  const [w, h] = source.size;
  const [left, top, width, height] = source.bounds;
  const x = Math.min(w - 1, Math.floor(u * w)) - left;
  const y = Math.min(h - 1, Math.floor(v * h)) - top;
  if (x < 0 || y < 0 || x >= width || y >= height) return false;
  const bit = y * width + x;
  return (source.bits[bit >> 3] & (1 << (bit & 7))) !== 0;
}

function decodeSource(source: BracketReliefSourceProof): BracketReliefSource | null {
  const [w, h] = source.size;
  const [left, top, width, height] = source.bounds;
  if (![source.image, w, h, left, top, width, height].every(Number.isInteger) ||
      source.image < 1 || source.image > 5 || w < 1 || h < 1 || w > MAX_SOURCE_SIDE || h > MAX_SOURCE_SIDE ||
      left < 0 || top < 0 || width < 1 || height < 1 || left + width > w || top + height > h) return null;
  const bytes = Math.ceil(width * height / 8);
  if (source.compatibleMask.length !== 4 * Math.ceil(bytes / 3)) return null;
  let bits: Uint8Array;
  try {
    bits = Uint8Array.from(atob(source.compatibleMask), character => character.charCodeAt(0));
  } catch {
    return null;
  }
  if (bits.length !== bytes) return null;
  const ready = { image: source.image, point: source.point, size: source.size, bounds: source.bounds,
    bits, verifiedAnchor: source.verifiedAnchor === true };
  return compatibleSourcePoint(ready, ready.point) ? ready : null;
}

export function prepareBracketReliefs(
  proofs: readonly BracketReliefProof[] | undefined,
  raster: SemanticReliefRaster,
  parts: ReadonlyMap<number, readonly number[]>,
  firstId: number,
): PreparedBracketRelief[] {
  const { width, height, firstHit } = raster;
  if (!proofs?.length || firstHit.length !== width * height) return [];
  return proofs.slice(0, 2).flatMap((proof, index) => {
    const faceSet = new Set(proof.faces);
    if (!faceSet.size || faceSet.size !== proof.faces.length || faceSet.size > MAX_NATIVE_FACES) return [];
    const partsHoldingFaces = [...parts].filter(([, faces]) => {
      if (faces.length < faceSet.size) return false;
      const own = new Set(faces);
      return proof.faces.every(face => Number.isInteger(face) && face >= 0 && own.has(face));
    });
    if (partsHoldingFaces.length !== 1) return [];
    const sources = new Map<number, BracketReliefSource>();
    for (const source of proof.sources.slice(0, 5)) {
      const ready = decodeSource(source);
      if (!ready || sources.has(ready.image)) continue;
      sources.set(ready.image, ready);
    }
    const hits: number[] = [];
    const visibleFaces = new Set<number>();
    let [left, top, right, bottom] = [width, height, 0, 0];
    for (let i = 0; i < firstHit.length; i++) {
      const face = firstHit[i];
      if (!faceSet.has(face)) continue;
      visibleFaces.add(face);
      hits.push(i);
      const x = i % width;
      const y = Math.floor(i / width);
      left = Math.min(left, x);
      top = Math.min(top, y);
      right = Math.max(right, x + 1);
      bottom = Math.max(bottom, y + 1);
    }
    if (!hits.length) return [];
    const cx = (left + right) * .5, cy = (top + bottom) * .5;
    let center = Infinity;
    let point: Point = [0, 0];
    for (const i of hits) {
      const x = i % width + .5, y = Math.floor(i / width) + .5;
      const distance = (x - cx) ** 2 + (y - cy) ** 2;
      if (distance >= center) continue;
      center = distance;
      point = [x / width, y / height];
    }
    return [{ kind: proof.kind, partId: partsHoldingFaces[0][0], sources, proposal: {
      id: firstId + index,
      faceIndices: [...visibleFaces].sort((a, b) => a - b),
      bbox: [left / width, top / height, right / width, bottom / height],
      point, polygon: [], angles: [], pixels: hits.length,
    } }];
  });
}

export function bracketSourceFor(
  relief: PreparedBracketRelief, image: number, observed: Point,
): BracketReliefSource | null {
  const source = relief.sources.get(image);
  return source && compatibleSourcePoint(source, observed) ? source : null;
}

export function bindBracketChoice(
  source: BracketReliefSource, observed: Point, chosen: Point,
): Point | null {
  return compatibleSourcePoint(source, observed) && compatibleSourcePoint(source, chosen) ? source.point : null;
}

export function reliefFaceSamples(raster: SemanticReliefRaster): ReadonlyMap<number, number> {
  const counts = new Map<number, number>();
  for (const face of raster.firstHit) {
    if (face >= 0 && face !== 0xffffffff) counts.set(face, (counts.get(face) ?? 0) + 1);
  }
  return counts;
}

function proposalSamples(faces: readonly number[], samples: ReadonlyMap<number, number>) {
  return faces.reduce((pixels, face) => pixels + (samples.get(face) ?? 0), 0);
}

export function bracketOverlap(
  complete: SemanticReliefProposal, candidate: Pick<SemanticReliefProposal, "faceIndices">,
  samples: ReadonlyMap<number, number>,
) {
  const known = new Set(complete.faceIndices);
  const inside = proposalSamples(candidate.faceIndices.filter(face => known.has(face)), samples);
  const area = proposalSamples(candidate.faceIndices, samples);
  return { area, containment: inside / Math.max(1, area), coverage: inside / Math.max(1, complete.pixels),
    overlap: inside / Math.max(1, complete.pixels + area - inside) };
}

export function comparableBracketOptions(
  complete: SemanticReliefProposal, proposals: readonly SemanticReliefProposal[],
  samples: ReadonlyMap<number, number>, excluded: ReadonlySet<number> = new Set(),
): SemanticReliefProposal[] {
  const [left, top, right, bottom] = complete.bbox;
  const span = right - left;
  if (span <= 0 || !complete.pixels) return [];
  return proposals.flatMap(proposal => {
    const [l, t, r, b] = proposal.bbox;
    const { area, containment, coverage, overlap } = bracketOverlap(complete, proposal, samples);
    // Real competing surfaces in the same frame must be wide enough for the requested span.
    // A tiny crop within the proof is evidence for one patch, not a comparable whole boundary.
    if (proposal.id === complete.id || excluded.has(proposal.id) || overlap >= .9 || r - l < .53 * span ||
        area < .16 * complete.pixels || (containment >= .85 && coverage < .47)) return [];
    const separation = Math.hypot((left + right - l - r) / 2, (top + bottom - t - b) / 2) / span;
    return [{ proposal, rank: separation + (area < .33 * complete.pixels ? .15 : 0) }];
  }).sort((a, b) => a.rank - b.rank || a.proposal.id - b.proposal.id).slice(0, 2).map(row => row.proposal);
}
