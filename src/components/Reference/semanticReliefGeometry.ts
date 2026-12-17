import { type Point } from "./referenceGeometry";
import { traceReferenceDetailOutline } from "./referenceDetailOutline";

type ReliefMesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };
type Box = [number, number, number, number];
type Vector = [number, number, number];

export interface SemanticReliefRaster {
  width: number;
  height: number;
  /** Original, zero-based mesh face at each locked-view sample. Either signed or unsigned -1 is empty. */
  firstHit: Int32Array | Uint32Array;
  towardCamera?: Vector;
}

export interface SemanticReliefProposal {
  id: number;
  faceIndices: number[];
  bbox: Box;
  point: Point;
  /** Exterior preview only. Use faceIndices for selection, including when the footprint has a hole. */
  polygon: Point[];
  angles: number[];
  pixels: number;
  surface?: { rimAlignment: number; insetFraction: number; insetCoverage: number };
}

export interface SemanticReliefOptions {
  cap?: number;
  active?: () => boolean;
}

// Sweep from shallow draft and bevel transitions through sharp relief boundaries.
const CREASE_ANGLES = [8, 15, 24, 36, 50, 65] as const;
const DEFAULT_CAP = 96;
const MAX_CAP = 128;

interface IndexedFace {
  id: number;
  box: Box;
  normal: Vector;
  center: Vector;
  hits: number;
}

interface Patch {
  faceIndices: number[];
  bbox: Box;
  angles: number[];
  pixels: number;
}

function workBudget(active: () => boolean) {
  let start = performance.now();
  return async () => {
    if (!active()) throw new DOMException("Relief proposal cancelled", "AbortError");
    if (performance.now() - start <= 10) return;
    await new Promise<void>(resolve => setTimeout(resolve, 0));
    if (!active()) throw new DOMException("Relief proposal cancelled", "AbortError");
    start = performance.now();
  };
}

export function unitNormal({ vertices, faces }: ReliefMesh, id: number): IndexedFace["normal"] | null {
  const a = 3 * faces[id * 3], b = 3 * faces[id * 3 + 1], c = 3 * faces[id * 3 + 2];
  const ux = vertices[b] - vertices[a], uy = vertices[b + 1] - vertices[a + 1], uz = vertices[b + 2] - vertices[a + 2];
  const vx = vertices[c] - vertices[a], vy = vertices[c + 1] - vertices[a + 1], vz = vertices[c + 2] - vertices[a + 2];
  const x = uy * vz - uz * vy, y = uz * vx - ux * vz, z = ux * vy - uy * vx;
  const length = Math.hypot(x, y, z);
  return Number.isFinite(length) && length > 0 ? [x / length, y / length, z / length] : null;
}

function growBox(box: Box, x0: number, y0: number, x1: number, y1: number) {
  box[0] = Math.min(box[0], x0);
  box[1] = Math.min(box[1], y0);
  box[2] = Math.max(box[2], x1);
  box[3] = Math.max(box[3], y1);
}

async function indexedFaces(
  mesh: ReliefMesh, editable: readonly number[] | Uint32Array, raster: SemanticReliefRaster,
  checkpoint: () => Promise<void>,
) {
  const { width, height, firstHit } = raster;
  const faceCount = mesh.faces.length / 3;
  const slot = new Uint32Array(faceCount);
  const found: IndexedFace[] = [];
  for (let i = 0; i < editable.length; i++) {
    const id = editable[i];
    if (Number.isInteger(id) && id >= 0 && id < faceCount && !slot[id]) {
      const normal = unitNormal(mesh, id);
      if (normal) {
        const { vertices, faces } = mesh;
        const a = faces[id * 3] * 3, b = faces[id * 3 + 1] * 3, c = faces[id * 3 + 2] * 3;
        const center: Vector = [
          (vertices[a] + vertices[b] + vertices[c]) / 3,
          (vertices[a + 1] + vertices[b + 1] + vertices[c + 1]) / 3,
          (vertices[a + 2] + vertices[b + 2] + vertices[c + 2]) / 3,
        ];
        found.push({ id, normal, center, box: [width, height, 0, 0], hits: 0 });
        slot[id] = found.length;
      }
    }
    if ((i & 4095) === 0) await checkpoint();
  }
  const sampleSlots = new Uint32Array(firstHit.length);
  for (let i = 0; i < firstHit.length; i++) {
    const index = slot[firstHit[i]];
    if (index) {
      sampleSlots[i] = index;
      const face = found[index - 1];
      const x = i % width, y = Math.floor(i / width);
      growBox(face.box, x, y, x + 1, y + 1);
      face.hits++;
    }
    if ((i & 4095) === 0) await checkpoint();
  }
  return { found, slot, sampleSlots };
}

type Neighbor = { a: number; b: number; cosine: number };

async function creaseNeighbors(
  mesh: ReliefMesh, found: IndexedFace[], slots: Uint32Array, checkpoint: () => Promise<void>,
) {
  type Edge = { first: number; second?: number; blocked: boolean };
  const edges = new Map<number | string, Edge>();
  const count = mesh.vertices.length / 3;
  const numericKeys = count <= Math.sqrt(Number.MAX_SAFE_INTEGER);
  const key = (a: number, b: number) => {
    const low = Math.min(a, b), high = Math.max(a, b);
    return numericKeys ? low * count + high : `${low}/${high}`;
  };
  function visit(id: number, use: (edge: number | string) => void) {
    const a = mesh.faces[3 * id], b = mesh.faces[3 * id + 1], c = mesh.faces[3 * id + 2];
    if (a === b || b === c || a === c) return;
    use(key(a, b));
    use(key(b, c));
    use(key(c, a));
  }
  for (let i = 0; i < found.length; i++) {
    visit(found[i].id, key => {
      const edge = edges.get(key);
      if (!edge) edges.set(key, { first: i, blocked: false });
      else if (edge.second === undefined) edge.second = i;
      else edge.blocked = true;
    });
    if ((i & 2047) === 0) await checkpoint();
  }
  // A protected third incident triangle still makes the edge non-manifold.
  for (let id = 0; id < slots.length; id++) {
    if (!slots[id]) visit(id, key => {
      const edge = edges.get(key);
      if (edge?.second !== undefined) edge.blocked = true;
    });
    if ((id & 2047) === 0) await checkpoint();
  }
  const neighbors: Neighbor[] = [];
  for (const edge of edges.values()) {
    if (edge.blocked || edge.second === undefined) continue;
    const a = found[edge.first].normal, b = found[edge.second].normal;
    neighbors.push({ a: edge.first, b: edge.second, cosine: a[0] * b[0] + a[1] * b[1] + a[2] * b[2] });
  }
  return neighbors;
}

async function collectPatches(
  found: IndexedFace[], neighbors: Neighbor[], raster: SemanticReliefRaster, sampleSlots: Uint32Array,
  checkpoint: () => Promise<void>,
) {
  // Ignore features smaller than a few raster samples and patches spanning most of the carrier.
  const minimum = Math.max(6, Math.floor(0.00014 * raster.firstHit.length));
  const maximum = 0.55 * found.reduce((sum, face) => sum + face.hits, 0);
  const repeated = new Map<string, Patch>();
  const { width, height } = raster;
  const sampleRegions = new Uint32Array(sampleSlots.length);
  const queue = new Uint32Array(sampleSlots.length);
  for (const angle of CREASE_ANGLES) {
    const parents = Uint32Array.from(found, (_, index) => index);
    const weights = new Uint8Array(found.length);
    const root = (index: number) => {
      while (parents[index] !== index) {
        parents[index] = parents[parents[index]];
        index = parents[index];
      }
      return index;
    };
    const cosine = Math.cos(angle * Math.PI / 180);
    for (let i = 0; i < neighbors.length; i++) {
      const join = neighbors[i];
      if (join.cosine >= cosine) {
        let a = root(join.a), b = root(join.b);
        if (a !== b) {
          if (weights[a] < weights[b]) [a, b] = [b, a];
          parents[b] = a;
          if (weights[a] === weights[b]) weights[a]++;
        }
      }
      if ((i & 4095) === 0) await checkpoint();
    }
    const counts = new Uint32Array(found.length);
    const roots = Uint32Array.from(found, (_, i) => root(i));
    for (let i = 0; i < found.length; i++) counts[roots[i]] += found[i].hits;
    for (let i = 0; i < sampleSlots.length; i++) {
      const slot = sampleSlots[i];
      const region = slot ? roots[slot - 1] : 0;
      const count = slot ? counts[region] : 0;
      sampleRegions[i] = count >= minimum && count <= maximum ? region + 1 : 0;
      if ((i & 4095) === 0) await checkpoint();
    }
    // The mesh gives physical connectivity across subpixel triangles. The projected footprint
    // still must be connected so a hidden gap cannot join two separate visible patches.
    for (let start = 0; start < sampleRegions.length; start++) {
      if ((start & 4095) === 0) await checkpoint();
      const region = sampleRegions[start];
      if (!region) continue;
      let size = 1;
      queue[0] = start;
      sampleRegions[start] = 0;
      const ids = new Set<number>();
      function enqueue(index: number) {
        if (sampleRegions[index] !== region) return;
        sampleRegions[index] = 0;
        queue[size++] = index;
      }
      for (let i = 0; i < size; i++) {
        const index = queue[i];
        ids.add(sampleSlots[index] - 1);
        const x = index % width, y = Math.floor(index / width);
        if (x > 0) enqueue(index - 1);
        if (x + 1 < width) enqueue(index + 1);
        if (y > 0) enqueue(index - width);
        if (y + 1 < height) enqueue(index + width);
        if ((i & 4095) === 4095) await checkpoint();
      }
      if (size < minimum) continue;
      const faceIndices: number[] = [];
      const bbox: Box = [width, height, 0, 0];
      let pixels = 0;
      for (const index of ids) {
        const face = found[index];
        faceIndices.push(face.id);
        growBox(bbox, ...face.box);
        pixels += face.hits;
      }
      // A triangle can itself straddle occluding geometry. Reject a footprint with substantial
      // spill into another island because selecting its original ID would affect both.
      if (pixels - size > Math.max(2, size * 0.05)) continue;
      faceIndices.sort((a, b) => a - b);
      const key = faceIndices.join(",");
      const old = repeated.get(key);
      if (old) {
        if (old.angles[old.angles.length - 1] !== angle) old.angles.push(angle);
      } else {
        repeated.set(key, { faceIndices, bbox, angles: [angle], pixels });
      }
    }
    await checkpoint();
  }
  return [...repeated.values()].sort((a, b) =>
    b.angles.length - a.angles.length || b.pixels - a.pixels || a.faceIndices[0] - b.faceIndices[0],
  );
}

type SurfaceSamples = Map<IndexedFace, number>;

function averageNormal(samples: SurfaceSamples): Vector | null {
  const normal: Vector = [0, 0, 0];
  let count = 0;
  for (const [face, weight] of samples) {
    for (let dim = 0; dim < 3; dim++) normal[dim] += face.normal[dim] * weight;
    count += weight;
  }
  const length = Math.hypot(...normal);
  // A rim with conflicting normal directions supplies no reliable reference plane.
  return count && length >= count * .55
    ? [normal[0] / length, normal[1] / length, normal[2] / length] : null;
}

function dot(a: Vector, b: Vector) {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

function weightedMedian(samples: SurfaceSamples, value: (face: IndexedFace) => number) {
  const values = [...samples].map(([face, weight]) => ({
    position: value(face), weight,
  })).sort((a, b) => a.position - b.position);
  const half = values.reduce((n, item) => n + item.weight, 0) / 2;
  let count = 0;
  for (const item of values) {
    count += item.weight;
    if (count >= half) return item.position;
  }
  return 0;
}

function measureSurface(
  patch: Patch, raster: SemanticReliefRaster, found: IndexedFace[], slots: Uint32Array,
): SemanticReliefProposal["surface"] {
  // Sample a narrow band in the locked view so hidden faces cannot supply the rim plane.
  const radius = Math.max(2, Math.round(.009 * Math.min(raster.width, raster.height)));
  const [left, top, right, bottom] = patch.bbox;
  const x0 = Math.max(0, left - radius), x1 = Math.min(raster.width, right + radius);
  const y0 = Math.max(0, top - radius), y1 = Math.min(raster.height, bottom + radius);
  const width = x1 - x0, height = y1 - y0;
  const distances = new Uint16Array(width * height).fill(radius + 1);
  const ids = new Set(patch.faceIndices);
  const inside = new Map<IndexedFace, number>();
  const rim = new Map<IndexedFace, number>();
  const sample = (x: number, y: number) => raster.firstHit[(y0 + y) * raster.width + x0 + x];

  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const i = y * width + x;
    if (ids.has(sample(x, y))) {
      distances[i] = 0;
      continue;
    }
    if (x > 0) distances[i] = Math.min(distances[i], distances[i - 1] + 1);
    if (y > 0) distances[i] = Math.min(distances[i], distances[i - width] + 1);
  }
  let rimCount = 0;
  for (let y = height - 1; y >= 0; y--) for (let x = width - 1; x >= 0; x--) {
    const i = y * width + x;
    if (x + 1 < width) distances[i] = Math.min(distances[i], distances[i + 1] + 1);
    if (y + 1 < height) distances[i] = Math.min(distances[i], distances[i + width] + 1);
    if (distances[i] > radius) continue;
    const face = found[slots[sample(x, y)] - 1];
    if (!face) continue;
    const samples = distances[i] === 0 ? inside : rim;
    samples.set(face, (samples.get(face) ?? 0) + 1);
    if (samples === rim) rimCount++;
  }
  const rimNormal = averageNormal(rim);
  if (!inside.size || rimCount < Math.max(6, .08 * patch.pixels) || !rimNormal) return;
  const min = inside.keys().next().value!.center.slice() as Vector;
  const max = [...min] as Vector;
  for (const face of [...inside.keys(), ...rim.keys()]) for (let dim = 0; dim < 3; dim++) {
    min[dim] = Math.min(min[dim], face.center[dim]);
    max[dim] = Math.max(max[dim], face.center[dim]);
  }
  const extent = Math.hypot(max[0] - min[0], max[1] - min[1], max[2] - min[2]);
  if (!extent) return;
  // First-hit rendering accepts both windings. Use the near side of the visible rim.
  if (raster.towardCamera) {
    const facing = dot(rimNormal, raster.towardCamera);
    if (Math.abs(facing) < .05) return;
    if (facing < 0) for (let dim = 0; dim < 3; dim++) rimNormal[dim] *= -1;
  }
  const rimHeight = weightedMedian(rim, ({ center }) => dot(center, rimNormal));
  let below = 0;
  for (const [face, count] of inside) {
    if (rimHeight - dot(face.center, rimNormal) > extent * .005) below += count;
  }
  return {
    rimAlignment: weightedMedian(inside, ({ normal }) => Math.abs(dot(normal, rimNormal))),
    insetFraction: (rimHeight - weightedMedian(inside, ({ center }) => dot(center, rimNormal))) / extent,
    insetCoverage: below / patch.pixels,
  };
}

function exteriorHull(points: Point[]) {
  const sorted = points.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const cross = (a: Point, b: Point, c: Point) =>
    (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
  const chain = (ordered: Point[]) => {
    const side: Point[] = [];
    for (const p of ordered) {
      while (side.length > 1 && cross(side[side.length - 2], side[side.length - 1], p) <= 0) side.pop();
      side.push(p);
    }
    return side.slice(0, -1);
  };
  return [...chain(sorted), ...chain(sorted.reverse())];
}

function footprint(patch: Patch, raster: SemanticReliefRaster) {
  const [x0, y0, x1, y1] = patch.bbox;
  const width = x1 - x0, height = y1 - y0;
  const pixels = new Uint8Array(width * height);
  const keep = new Set(patch.faceIndices);
  const extremes: Point[] = [];
  for (let y = 0; y < height; y++) {
    let start = width, end = 0;
    for (let x = 0; x < width; x++) {
      if (!keep.has(raster.firstHit[(y0 + y) * raster.width + x0 + x])) continue;
      pixels[y * width + x] = 1;
      start = Math.min(start, x);
      end = x + 1;
    }
    if (start < end) extremes.push([start, y], [start, y + 1], [end, y], [end, y + 1]);
  }
  const outline = traceReferenceDetailOutline({ width, height, pixels });
  const position = ([x, y]: Point): Point => [(x0 + x) / raster.width, (y0 + y) / raster.height];
  if (outline) {
    const normalize = ([x, y]: Point): Point => position([x * width, y * height]);
    return { point: normalize(outline.anchor), polygon: outline.contour.map(normalize) };
  }
  // Preserve exact IDs when the mask is thin, pierced, or partly occluded. The fallback is a preview outline.
  let best = Number.POSITIVE_INFINITY;
  let core: Point = [0, 0];
  for (let i = 0; i < pixels.length; i++) {
    if (!pixels[i]) continue;
    const x = i % width + 0.5, y = Math.floor(i / width) + 0.5;
    const distance = (x - width / 2) ** 2 + (y - height / 2) ** 2;
    if (distance < best) {
      best = distance;
      core = [x, y];
    }
  }
  return { point: position(core), polygon: exteriorHull(extremes).map(position) };
}

/** Jointly use mesh creases and the locked orthographic first-hit projection. */
export async function proposeSemanticReliefs(
  mesh: ReliefMesh, editableFaceIds: readonly number[] | Uint32Array, raster: SemanticReliefRaster,
  { cap = DEFAULT_CAP, active = () => true }: SemanticReliefOptions = {},
): Promise<SemanticReliefProposal[]> {
  const checkpoint = workBudget(active);
  await checkpoint();
  const { width, height, firstHit } = raster;
  if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) || width < 1 || height < 1 ||
      firstHit.length !== width * height || mesh.vertices.length % 3 !== 0 || mesh.faces.length % 3 !== 0 ||
      !Number.isSafeInteger(cap) || cap < 1) return [];
  const { found, slot, sampleSlots } = await indexedFaces(mesh, editableFaceIds, raster, checkpoint);
  if (!found.length) return [];
  const neighbors = await creaseNeighbors(mesh, found, slot, checkpoint);
  const ranked = await collectPatches(found, neighbors, raster, sampleSlots, checkpoint);
  const candidates: SemanticReliefProposal[] = [];
  for (const patch of ranked.slice(0, Math.min(cap, MAX_CAP))) {
    const [x0, y0, x1, y1] = patch.bbox;
    candidates.push({ ...patch, id: candidates.length + 1, bbox: [x0 / width, y0 / height, x1 / width, y1 / height],
      ...footprint(patch, raster), surface: measureSurface(patch, raster, found, slot) });
    await checkpoint();
  }
  return candidates;
}
