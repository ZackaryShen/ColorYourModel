import { Vector3, type BufferGeometry, type OrthographicCamera } from "three";
import type { MeshBVH } from "three-mesh-bvh";
import type { BoundingBox } from "../../types/mesh";
import {
  connectedSurface, inside, isSimple, pick, project, selectVisible,
  type FaceProjectionCache, type Point,
} from "./referenceGeometry";

const alwaysActive = () => true;
const PART_LIMIT = 24;
const TIME_SLICE_MS = 12;
const PART_VISIBILITY_RESOLUTION = 56;

type MeshArrays = { vertices: ArrayLike<number>; faces: ArrayLike<number> };

export interface SemanticTopology {
  faceToPart: Uint32Array;
  parts: ReadonlyMap<number, number[]>;
}

export interface SemanticMarker {
  id: number;
  point: Point;
  label: Point;
  samples: number;
}

function checkActive(active: () => boolean) {
  if (!active()) throw new DOMException("Semantic selection cancelled", "AbortError");
}

async function resume(active: () => boolean) {
  await new Promise<void>(resolve => setTimeout(resolve, 0));
  checkActive(active);
  return performance.now();
}

/** Reveal the sides and raised features of a detached plate without changing the user's view. */
export function thinPartViews(bounds: BoundingBox, vertices?: ArrayLike<number>) {
  const spans = bounds.max.map((value, axis) => ({ axis, size: value - bounds.min[axis] }))
    .sort((a, b) => a.size - b.size);
  const [depth, height, width] = spans;
  // The smaller in-plane span must dominate depth and be large enough to show a surface.
  if (height.size <= 0 || depth.size > height.size * 0.27 || height.size < width.size * 0.2) return null;
  const up = vertices?.length
    ? plateUp(vertices, bounds, width.axis, height.axis)
    : new Vector3().setComponent(height.axis, 1);
  const broadViews = [1, -1].map(side => ({
    direction: new Vector3().setComponent(depth.axis, side),
    up,
  }));
  if (depth.size < height.size * 0.2) return broadViews;

  // A raised rim or relief can disappear in a broad-side projection. Show its side profile
  // from either broad face, since the visible face in the assembly depends on the design.
  const elevation = Math.PI / 6;
  const obliqueViews = broadViews.map(({ direction }) => ({
    direction: direction.clone().multiplyScalar(Math.sin(elevation)).addScaledVector(up, -Math.cos(elevation)),
    up,
  }));
  return [...broadViews, ...obliqueViews];
}

function plateUp(vertices: ArrayLike<number>, bounds: BoundingBox, width: number, height: number) {
  const stride = 3 * Math.max(1, Math.ceil(vertices.length / (3 * 16384)));
  const originX = bounds.min[width], originY = bounds.min[height];
  let n = 0, sumX = 0, sumY = 0, xx = 0, yy = 0, xy = 0;
  for (let i = 0; i < vertices.length; i += stride) {
    const x = vertices[i + width] - originX;
    const y = vertices[i + height] - originY;
    sumX += x;
    sumY += y;
    xx += x * x;
    yy += y * y;
    xy += x * y;
    n++;
  }
  const averageX = sumX / n, averageY = sumY / n;
  const varianceX = xx / n - averageX ** 2, varianceY = yy / n - averageY ** 2;
  const angle = 0.5 * Math.atan2(2 * (xy / n - averageX * averageY), varianceX - varianceY);
  const cos = Math.cos(angle), sin = Math.sin(angle);

  let minX = Infinity, maxX = -Infinity;
  for (let i = 0; i < vertices.length; i += stride) {
    const x = (vertices[i + width] - originX) * cos + (vertices[i + height] - originY) * sin;
    minX = Math.min(minX, x);
    maxX = Math.max(maxX, x);
  }
  // Put the wide end above the center when the silhouette has a clear wide end.
  const margin = (maxX - minX) * 0.12;
  let endHeight = 0, endCount = 0;
  for (let i = 0; i < vertices.length; i += stride) {
    const x = vertices[i + width] - originX;
    const y = vertices[i + height] - originY;
    const across = x * cos + y * sin;
    if (across < minX + margin || across > maxX - margin) {
      endHeight += -(x - averageX) * sin + (y - averageY) * cos;
      endCount++;
    }
  }
  const sign = endHeight < -endCount * Math.sqrt(varianceY) * 0.1 ? -1 : 1;
  return new Vector3().setComponent(width, -sin * sign).setComponent(height, cos * sign);
}

/** Original vertex indices preserve separate 3MF parts and welded STL topology. */
export async function buildSemanticParts(
  faces: ArrayLike<number>,
  vertexCount: number,
  editableFaceIds: readonly number[],
  active = alwaysActive,
): Promise<SemanticTopology> {
  checkActive(active);
  const parents = new Uint32Array(vertexCount);
  const ranks = new Uint8Array(vertexCount);
  // Zero identifies a root, including vertex 0. Links use one-based indices.
  function find(vertex: number): number {
    let root = vertex;
    while (parents[root]) root = parents[root] - 1;
    while (vertex !== root) {
      const next = parents[vertex] - 1;
      parents[vertex] = root + 1;
      vertex = next;
    }
    return root;
  }
  function link(a: number, b: number) {
    a = find(a);
    b = find(b);
    if (a === b) return;
    if (ranks[a] < ranks[b]) [a, b] = [b, a];
    parents[b] = a + 1;
    if (ranks[a] === ranks[b]) ranks[a]++;
  }

  let lastPaint = performance.now();
  for (let corner = 0; corner < faces.length; corner += 3) {
    link(faces[corner], faces[corner + 1]);
    link(faces[corner], faces[corner + 2]);
    if (corner % 12288 === 0 && performance.now() - lastPaint > TIME_SLICE_MS)
      lastPaint = await resume(active);
  }

  const partByRoot = new Uint32Array(vertexCount);
  const faceToPart = new Uint32Array(faces.length / 3);
  let nextPart = 1;
  for (let face = 0; face < faceToPart.length; face++) {
    const root = find(faces[face * 3]);
    faceToPart[face] = partByRoot[root] ||= nextPart++;
    if (face % 4096 === 0 && performance.now() - lastPaint > TIME_SLICE_MS)
      lastPaint = await resume(active);
  }
  const parts = new Map<number, number[]>();
  for (let i = 0; i < editableFaceIds.length; i++) {
    const face = editableFaceIds[i];
    const id = faceToPart[face];
    const part = parts.get(id);
    if (part) part.push(face);
    else parts.set(id, [face]);
    if (i % 4096 === 0 && performance.now() - lastPaint > TIME_SLICE_MS)
      lastPaint = await resume(active);
  }
  return { faceToPart, parts };
}

/** Put labels near a well-inside first hit even when the part itself is concave. */
export async function findVisibleSemanticParts(
  { faceToPart, parts }: SemanticTopology,
  pickFace: (point: Point) => number | null,
  active = alwaysActive,
  resolution = PART_VISIBILITY_RESOLUTION,
): Promise<SemanticMarker[]> {
  checkActive(active);
  const grid = new Uint32Array(resolution * resolution);
  const sight = new Map<number, number[]>();
  const at = (i: number): Point => [
    (i % resolution + 0.5) / resolution,
    (Math.floor(i / resolution) + 0.5) / resolution,
  ];
  let lastPaint = performance.now();
  for (let i = 0; i < grid.length; i++) {
    const face = pickFace(at(i));
    if (face !== null && parts.has(faceToPart[face])) {
      const id = faceToPart[face];
      grid[i] = id;
      const samples = sight.get(id);
      if (samples) samples.push(i);
      else sight.set(id, [i]);
    }
    if (i % 32 === 0 && performance.now() - lastPaint > TIME_SLICE_MS)
      lastPaint = await resume(active);
  }

  const markers: SemanticMarker[] = [];
  const ranked = [...sight]
    .sort(([a, left], [b, right]) => right.length - left.length || a - b)
    .slice(0, PART_LIMIT);
  for (const [id, samples] of ranked) {
    let meanX = 0, meanY = 0;
    for (const i of samples) {
      const [x, y] = at(i);
      meanX += x / samples.length;
      meanY += y / samples.length;
    }
    let best = samples[0], bestScore = -Infinity;
    for (const i of samples) {
      const [x, y] = at(i);
      let interior = 0;
      for (let dy = -1; dy <= 1; dy++) {
        const row = Math.floor(i / resolution) + dy;
        if (row < 0 || row >= resolution) continue;
        for (let dx = -1; dx <= 1; dx++) {
          const col = i % resolution + dx;
          if (col >= 0 && col < resolution && grid[row * resolution + col] === id)
            interior++;
        }
      }
      const score = interior - Math.hypot(x - meanX, y - meanY);
      if (score > bestScore) {
        best = i;
        bestScore = score;
      }
    }
    const point = at(best);
    const label = placeLabel(point, markers);
    markers.push({ id, point, label, samples: samples.length });
  }
  return markers;
}

function rasterizeSilhouetteTriangle(pixels: Uint8Array, side: number, a: Point, b: Point, c: Point) {
  const edge = ([x, y]: Point, [u, v]: Point, px: number, py: number) =>
    (u - x) * (py - y) - (v - y) * (px - x);
  const area = edge(a, b, c[0], c[1]);
  if (Math.abs(area) < 1e-12) return;
  const sign = Math.sign(area);
  const firstX = Math.max(0, Math.ceil(side * Math.min(a[0], b[0], c[0]) - .5));
  const lastX = Math.min(side - 1, Math.floor(side * Math.max(a[0], b[0], c[0]) - .5));
  const firstY = Math.max(0, Math.ceil(side * Math.min(a[1], b[1], c[1]) - .5));
  const lastY = Math.min(side - 1, Math.floor(side * Math.max(a[1], b[1], c[1]) - .5));
  for (let y = firstY; y <= lastY; y++) {
    for (let x = firstX; x <= lastX; x++) {
      const i = y * side + x;
      if (pixels[i]) continue;
      const px = (x + .5) / side, py = (y + .5) / side;
      if (sign * edge(a, b, px, py) >= -1e-12 && sign * edge(b, c, px, py) >= -1e-12 &&
          sign * edge(c, a, px, py) >= -1e-12) pixels[i] = 1;
    }
  }
}

/** Compare first hits to the same part projected in isolation at the locked viewpoint. */
export async function findMostlyVisibleSemanticParts(
  mesh: MeshArrays,
  { faceToPart, parts }: SemanticTopology,
  markers: readonly SemanticMarker[],
  camera: OrthographicCamera,
  pickFace: (point: Point) => number | null,
  active = alwaysActive,
): Promise<Set<number>> {
  checkActive(active);
  const side = PART_VISIBILITY_RESOLUTION;
  const coarse = new Uint8Array(side * side);
  const fineSide = 2 * side;
  const fine = new Uint8Array(fineSide * fineSide);
  const points: (Point | undefined)[] = [];
  const vector = new Vector3();
  function vertex(id: number): Point {
    const i = id * 3;
    return points[id] ??= project(vector.set(mesh.vertices[i], mesh.vertices[i + 1], mesh.vertices[i + 2]), camera);
  }
  const wholePartIds = new Set<number>();
  let lastPaint = performance.now();
  async function silhouette(faces: readonly number[], pixels: Uint8Array, side: number) {
    pixels.fill(0);
    for (const [index, face] of faces.entries()) {
      const i = face * 3;
      rasterizeSilhouetteTriangle(pixels, side, vertex(mesh.faces[i]), vertex(mesh.faces[i + 1]), vertex(mesh.faces[i + 2]));
      if (index % 128 === 0 && performance.now() - lastPaint > TIME_SLICE_MS) lastPaint = await resume(active);
    }
    return pixels.reduce((count, inside) => count + inside, 0);
  }
  for (const { id, samples } of markers) {
    const faces = parts.get(id) ?? [];
    let projected = await silhouette(faces, coarse, side);
    let visible = samples;
    // Near the cutoff, a shallow strip can cover one extra column of coarse samples.
    // Resample only the isolated footprint to avoid a second full-view ray pass.
    if (Math.abs(samples * 2 - projected) <= Math.ceil(Math.sqrt(projected))) {
      const refined = await silhouette(faces, fine, fineSide);
      if (refined) {
        projected = refined;
        visible = 0;
        for (let i = 0; i < fine.length; i++) {
          if (!fine[i]) continue;
          const face = pickFace([(i % fineSide + .5) / fineSide, (Math.floor(i / fineSide) + .5) / fineSide]);
          if (face !== null && faceToPart[face] === id) visible++;
          if (performance.now() - lastPaint > TIME_SLICE_MS) lastPaint = await resume(active);
        }
      }
    }
    // A mostly occluded part can still contain editable detail, but its fragment does not identify the whole piece.
    if (projected && visible * 2 >= projected) wholePartIds.add(id);
  }
  checkActive(active);
  return wholePartIds;
}

function placeLabel(point: Point, markers: SemanticMarker[]): Point {
  const clamp = (n: number) => Math.max(0.037, Math.min(0.963, n));
  let label: Point = [clamp(point[0]), clamp(point[1])];
  const spare = (x: number, y: number) => markers.every(({ label: [lx, ly] }) =>
    Math.hypot(lx - x, ly - y) >= 0.045);
  if (spare(...label)) return label;
  for (const radius of [0.047, 0.073, 0.1]) {
    for (let i = 0; i < 8; i++) {
      const angle = i * Math.PI / 4;
      label = [
        clamp(point[0] + radius * Math.cos(angle)),
        clamp(point[1] + radius * Math.sin(angle)),
      ];
      if (spare(...label)) return label;
    }
  }
  return point;
}

/** The target contour cuts the first-hit surface and stays on the anchored part. */
export async function selectSemanticContour(
  mesh: MeshArrays,
  topology: SemanticTopology,
  geometry: BufferGeometry,
  tree: MeshBVH,
  faceIds: number[],
  camera: OrthographicCamera,
  contour: Point[],
  anchor: Point,
  partIds: number[],
  active = alwaysActive,
  cache?: FaceProjectionCache,
): Promise<number[]> {
  checkActive(active);
  if (!isSimple(contour) || !inside(anchor, contour)
    || partIds.some(id => !topology.parts.has(id))) return [];
  const local = pick(tree, camera, anchor)?.faceIndex;
  if (local == null) return [];
  const seedFace = faceIds[local];
  const seedPart = topology.faceToPart[seedFace];
  if (!topology.parts.has(seedPart) || (partIds.length && !partIds.includes(seedPart))) return [];

  const visible: number[] = [];
  const excluded = new Set<number>();
  let lastPaint = performance.now();
  for (let start = 0; start < faceIds.length; start += 4096) {
    const hits = selectVisible(geometry, tree, faceIds, camera, contour, excluded, [],
      cache, start, Math.min(start + 4096, faceIds.length));
    for (const face of hits)
      if (topology.faceToPart[face] === seedPart) visible.push(face);
    if (performance.now() - lastPaint > TIME_SLICE_MS)
      lastPaint = await resume(active);
  }

  let selectedSeed = visible.includes(seedFace) ? seedFace : null;
  if (selectedSeed === null) {
    // A coarse hit triangle may have its centre outside the contour. Try its
    // edge neighbours before giving up, without jumping across the part.
    const seedVertices = new Set([
      mesh.faces[seedFace * 3], mesh.faces[seedFace * 3 + 1], mesh.faces[seedFace * 3 + 2],
    ]);
    const center = new Vector3(), corner = new Vector3();
    let nearest = Infinity;
    for (const face of visible) {
      let shared = 0;
      for (let i = 0; i < 3; i++)
        if (seedVertices.has(mesh.faces[face * 3 + i])) shared++;
      if (shared < 2) continue;
      center.set(0, 0, 0);
      for (let i = 0; i < 3; i++)
        center.add(corner.fromArray(mesh.vertices, mesh.faces[face * 3 + i] * 3));
      const [x, y] = project(center.multiplyScalar(1 / 3), camera);
      const distance = Math.hypot(x - anchor[0], y - anchor[1]);
      if (distance < nearest) {
        nearest = distance;
        selectedSeed = face;
      }
    }
  }
  checkActive(active);
  return selectedSeed == null ? [] : connectedSurface(mesh, visible, selectedSeed);
}

export async function paintSemanticMarkers(
  source: string,
  markers: SemanticMarker[],
): Promise<string> {
  if (!markers.length) return source;
  const image = new Image();
  image.src = source;
  await image.decode();
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(image.naturalWidth, 512);
  canvas.height = Math.round(canvas.width * image.naturalHeight / image.naturalWidth);
  const context = canvas.getContext("2d");
  if (!context) throw Error("Could not annotate the model view");
  const w = canvas.width, h = canvas.height;
  context.drawImage(image, 0, 0, w, h);
  const font = Math.max(13, Math.round(w * 0.026));
  context.font = `bold ${font}px system-ui, sans-serif`;
  context.textAlign = "center";
  context.textBaseline = "middle";
  for (const marker of markers) {
    const [x, y] = [marker.label[0] * w, marker.label[1] * h];
    const label = String(marker.id);
    const radius = Math.max(font * 0.67, context.measureText(label).width * 0.6);
    context.strokeStyle = "#72d8ff";
    context.lineWidth = 2;
    if (marker.label[0] !== marker.point[0] || marker.label[1] !== marker.point[1]) {
      context.beginPath();
      context.moveTo(marker.point[0] * w, marker.point[1] * h);
      context.lineTo(x, y);
      context.stroke();
    }
    context.fillStyle = "#132332";
    context.beginPath();
    context.arc(x, y, radius, 0, 2 * Math.PI);
    context.fill();
    context.stroke();
    context.fillStyle = "#fff";
    context.fillText(label, x, y + 0.5);
  }
  return canvas.toDataURL("image/jpeg", 0.92);
}
