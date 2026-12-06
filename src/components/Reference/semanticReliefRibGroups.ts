import type { Point } from "./referenceGeometry";
import type { SemanticReliefProposal, SemanticReliefRaster } from "./semanticReliefGeometry";

type Vector = readonly [number, number, number];
type Side = "left" | "right";
type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };

export interface SemanticReliefRibGroup extends SemanticReliefProposal {
  side: Side;
  lineCount: number;
}

export interface SemanticReliefRibOptions {
  /** Points on two vertically separated, independently witnessed model features. */
  frame: { upper: Point; lower: Point };
  modelUp?: Vector;
  active?: () => boolean;
}

export interface SemanticReliefRibBinding {
  side: Side;
  parity: "direct" | "reflected" | "unknown";
  sourceTowardCamera?: Point | readonly [number, number] | null;
  targetTowardCamera?: Vector;
}

type Sample = { index: number; x: number; y: number };
type LineGroup = { slope: number; positions: number[]; support: number };

export function bindSemanticReliefRibGroup(groups: readonly SemanticReliefRibGroup[], binding: SemanticReliefRibBinding) {
  const { side, parity, sourceTowardCamera: source, targetTowardCamera: target } = binding;
  if (parity !== "direct" || !source || !target) return null;
  const sourceLength = Math.hypot(...source), targetLength = Math.hypot(target[0], target[1]);
  if (sourceLength < .9 || targetLength < .35) return null;
  const agreement = (source[0] * target[0] + source[1] * target[1]) / (sourceLength * targetLength);
  if (!(agreement >= .65)) return null;
  const matching = groups.filter(group => group.side === side);
  return matching.length === 1 ? matching[0] : null;
}

function viewUp(toward: Vector, up: Vector): Vector | null {
  const viewingLength = Math.hypot(...toward);
  if (!viewingLength) return null;
  const axial = (up[0] * toward[0] + up[1] * toward[1] + up[2] * toward[2]) / (viewingLength ** 2);
  const screenUp: Vector = [up[0] - axial * toward[0], up[1] - axial * toward[1], up[2] - axial * toward[2]];
  const length = Math.hypot(...screenUp);
  return length > .1 ? [screenUp[0] / length, screenUp[1] / length, screenUp[2] / length] : null;
}

function slopes(mesh: Mesh, editable: ArrayLike<number>, toward: Vector, up: Vector) {
  const result = new Float32Array(mesh.faces.length / 3).fill(NaN);
  const { vertices, faces } = mesh;
  for (let i = 0; i < editable.length; i++) {
    const id = editable[i];
    if (!Number.isInteger(id) || id < 0 || id >= result.length) continue;
    const a = 3 * faces[id * 3], b = 3 * faces[id * 3 + 1], c = 3 * faces[id * 3 + 2];
    const ux = vertices[b] - vertices[a], uy = vertices[b + 1] - vertices[a + 1], uz = vertices[b + 2] - vertices[a + 2];
    const vx = vertices[c] - vertices[a], vy = vertices[c + 1] - vertices[a + 1], vz = vertices[c + 2] - vertices[a + 2];
    const x = uy * vz - uz * vy, y = uz * vx - ux * vz, z = ux * vy - uy * vx;
    const length = Math.hypot(x, y, z);
    if (!length) continue;
    const facing = x * toward[0] + y * toward[1] + z * toward[2];
    result[id] = (facing < 0 ? -1 : 1) * (x * up[0] + y * up[1] + z * up[2]) / length;
  }
  return result;
}

function collectLineGroup(samples: readonly Sample[], scale: number) {
  const binSize = Math.max(1, .035 * scale);
  const origin = Math.ceil(scale / binSize);
  const counts = new Uint16Array(Math.ceil(6 * scale / binSize) + origin + 1);
  const previousX = new Int32Array(counts.length);
  let best: LineGroup | undefined;
  for (let step = 4; step <= 32; step++) {
    const slope = -.025 * step;
    counts.fill(0);
    previousX.fill(-1);
    for (const { x, y } of samples) {
      const column = Math.round(x + 2 * scale);
      const bin = Math.round((y - slope * x) / binSize) + origin;
      if (bin < 0 || bin >= counts.length || previousX[bin] === column) continue;
      counts[bin]++;
      previousX[bin] = column;
    }
    const strongest = Array.from(counts, (_, i) => i)
      .filter(i => counts[i] >= .49 * scale)
      .sort((a, b) => counts[b] - counts[a]);
    const peaks: number[] = [];
    for (const index of strongest) {
      if (peaks.every(peak => Math.abs(peak - index) * binSize >= .085 * scale)) peaks.push(index);
    }
    // Keep the strongest run of nearby lines. Independent long edges do not form a bank.
    peaks.sort((a, b) => a - b);
    let start = 0;
    for (let end = 0; end < peaks.length; end++) {
      const complete = end + 1 === peaks.length || (peaks[end + 1] - peaks[end]) * binSize >= .27 * scale;
      if (!complete) continue;
      const run = peaks.slice(start, end + 1);
      start = end + 1;
      if (run.length < 4) continue;
      const support = run.reduce((sum, index) => sum + counts[index], 0);
      if (!best || run.length > best.positions.length || (run.length === best.positions.length && support > best.support)) {
        best = { slope, positions: run.map(index => (index - origin) * binSize), support };
      }
    }
  }
  return best;
}

async function yieldToUi(active: () => boolean) {
  if (!active()) throw new DOMException("Rib group proposal cancelled", "AbortError");
  await new Promise<void>(resolve => setTimeout(resolve, 0));
  if (!active()) throw new DOMException("Rib group proposal cancelled", "AbortError");
}

/** Group repeated, diagonally aligned pairs of visible opposing mesh flanks. */
export async function proposeSemanticReliefRibGroups(
  mesh: Mesh, editable: readonly number[] | Uint32Array, raster: SemanticReliefRaster,
  { frame: { upper, lower }, modelUp = [0, 0, 1], active = () => true }: SemanticReliefRibOptions,
): Promise<SemanticReliefRibGroup[]> {
  const { firstHit, width, height, towardCamera } = raster;
  if (!towardCamera || width * height !== firstHit.length || width < 32 || height < 32 ||
      ![...upper, ...lower].every(u => u >= 0 && u <= 1)) return [];
  const up = viewUp(towardCamera, modelUp);
  const span = (lower[1] - upper[1]) * height;
  const lean = (lower[0] - upper[0]) * width / span;
  if (!up || span < 9 || span > .24 * height || Math.abs(lean) > .4) return [];
  await yieldToUi(active);
  const faceSlopes = slopes(mesh, editable, towardCamera, up);
  const hitCounts = new Uint32Array(faceSlopes.length);
  for (let i = 0; i < firstHit.length; i++) {
    const face = firstHit[i];
    if (Number.isFinite(faceSlopes[face])) hitCounts[face]++;
  }
  const ox = upper[0] * width, oy = upper[1] * height;
  const reach = Math.min(16, Math.max(2, Math.round(.08 * span)));
  const band = Math.max(1, Math.round(.028 * span));
  const results: SemanticReliefRibGroup[] = [];
  for (const side of ["left", "right"] as const) {
    const direction = side === "left" ? -1 : 1;
    const xMin = Math.max(0, Math.floor(ox + Math.min(0, 3.65 * span * direction) - span));
    const xMax = Math.min(width - 1, Math.ceil(ox + Math.max(0, 3.65 * span * direction) + span));
    const yMin = Math.max(reach, Math.ceil(oy - .65 * span));
    const yMax = Math.min(height - 1 - reach, Math.floor(oy + 2 * span));
    const positions: Sample[] = [];
    const peaks = (index: number, stride: number) => {
      let flags = 0;
      for (let n = 1; n <= reach; n++) {
        const tilt = faceSlopes[firstHit[index + n * stride]];
        if (!Number.isFinite(tilt)) break;
        if (tilt > .29) flags |= 1;
        if (tilt < -.29) flags |= 2;
      }
      return flags;
    };
    const within = (x: number) => x >= .78 * span && x <= 3.65 * span;
    for (let x = xMin; x <= xMax; x++) {
      for (let y = yMin; y <= yMax; y++) {
        const localY = y - oy, localX = direction * (x - ox - lean * localY);
        if (!within(localX)) continue;
        const index = y * width + x;
        if (!Number.isFinite(faceSlopes[firstHit[index]])) continue;
        const above = peaks(index, -width), below = peaks(index, width);
        const opposing = ((above & 1) && (below & 2)) || ((above & 2) && (below & 1));
        if (!opposing) continue;
        positions.push({ index, x: localX, y: localY });
      }
      if ((x & 31) === 0 && !active()) throw new DOMException("Rib group proposal cancelled", "AbortError");
    }
    await yieldToUi(active);
    const lines = collectLineGroup(positions, span);
    if (!lines) continue;
    const supports = new Uint32Array(faceSlopes.length);
    const selectedPixels = new Uint8Array(firstHit.length);
    for (const { index } of positions) {
      for (let dy = -band; dy <= band; dy++) for (let dx = -band + Math.abs(dy); dx <= band - Math.abs(dy); dx++) {
        const x = index % width + dx, y = Math.floor(index / width) + dy;
        if (x < 0 || x >= width || y < yMin || y > yMax) continue;
        const dest = y * width + x;
        const localY = y - oy, localX = direction * (x - ox - lean * localY);
        const intercept = localY - lines.slope * localX;
        if (!within(localX) || selectedPixels[dest] ||
            !lines.positions.some(peak => Math.abs(intercept - peak) <= .085 * span)) continue;
        const face = firstHit[dest];
        if (!Number.isFinite(faceSlopes[face])) continue;
        selectedPixels[dest] = 1;
        supports[face]++;
      }
    }
    const faces: number[] = [];
    const selected = new Uint8Array(faceSlopes.length);
    for (let face = 0; face < faceSlopes.length; face++) {
      // Original triangles can cross a narrow crease. Require a majority of the visible footprint.
      if (supports[face] && supports[face] >= .52 * hitCounts[face]) {
        faces.push(face);
        selected[face] = 1;
      }
    }
    if (!faces.length) continue;
    let l = width, t = height, r = 0, b = 0, pixels = 0;
    const shown: number[] = [];
    for (let i = 0; i < firstHit.length; i++) {
      if (!selected[firstHit[i]]) continue;
      const x = i % width, y = Math.floor(i / width);
      l = Math.min(l, x); t = Math.min(t, y); r = Math.max(r, x + 1); b = Math.max(b, y + 1);
      shown.push(i);
      pixels++;
    }
    const midX = (l + r) / 2, midY = (t + b) / 2;
    let point: Point = [0, 0], distance = Infinity;
    for (const i of shown) {
      const x = i % width + .5, y = Math.floor(i / width) + .5;
      const d = (x - midX) ** 2 + (y - midY) ** 2;
      if (d >= distance) continue;
      distance = d;
      point = [x / width, y / height];
    }
    results.push({ side, id: side === "left" ? 501 : 502, lineCount: lines.positions.length,
      faceIndices: faces, bbox: [l / width, t / height, r / width, b / height], point,
      polygon: [], angles: [], pixels });
  }
  if (results.length === 2) {
    // A face spanning both banks cannot carry two overlapping semantic labels.
    const first = new Set(results[0].faceIndices);
    const overlap = results[1].faceIndices.some(id => first.has(id));
    if (overlap) return [];
  }
  return results;
}
