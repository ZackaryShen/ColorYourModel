import {
  BufferGeometry,
  DoubleSide,
  OrthographicCamera,
  Ray,
  Vector3,
} from "three";
import type { MeshBVH } from "three-mesh-bvh";

export type Point = [number, number];

/** Opposite samples cancel a sloping cheek. An eye bump or socket should bend
 * consistently in several directions at both an inner and an outer scale. */
export function hasEyeRelief(center: Point, eyeSpacing: number, depth: (p: Point) => number | null) {
  const middle = depth(center);
  if (middle === null || eyeSpacing <= 0) return false;
  // The annotated test meshes span eye diameters of roughly 1/6 to 1/3 of the eye spacing.
  let polarity = 0;
  for (const fraction of [0.08, 0.15]) {
    const radius = eyeSpacing * fraction;
    let raised = 0, recessed = 0;
    for (let i = 0; i < 8; i++) {
      const dx = radius * Math.cos(i * Math.PI / 8), dy = radius * Math.sin(i * Math.PI / 8);
      const a = depth([center[0] + dx, center[1] + dy]);
      const b = depth([center[0] - dx, center[1] - dy]);
      if (a === null || b === null) continue;
      const relief = (middle - (a + b) / 2) / radius;
      // A 1:10 rise over run excludes shallow cheeks. Six diameters tolerate two occluded ones.
      if (relief > 0.1) raised++;
      if (relief < -0.1) recessed++;
    }
    const sign = raised >= 6 ? 1 : recessed >= 6 ? -1 : 0;
    if (!sign || (polarity && polarity !== sign)) return false;
    polarity = sign;
  }
  return true;
}

/** Estimate a circular protrusion only when a depth-slope break agrees around the anchor. */
export function estimateGlobeRadius(
  center: Point,
  extent: number,
  depth: (p: Point) => number | null,
): number {
  if (extent <= 0) return 0;
  const bands: number[] = [];
  const step = extent / 24;
  for (let ray = 0; ray < 16; ray++) {
    const angle = (ray * Math.PI) / 8;
    const profile = Array.from({ length: 25 }, (_, i) =>
      depth([
        center[0] + step * i * Math.cos(angle),
        center[1] + step * i * Math.sin(angle),
      ]),
    );
    let peak = step * 0.35,
      index = -1;
    for (let i = 3; i < profile.length - 2; i++) {
      const [a, b, c] = profile.slice(i - 1, i + 2);
      if (a == null || b == null || c == null) continue;
      const bend = a - 2 * b + c;
      if (bend > peak) {
        peak = bend;
        index = i;
      }
    }
    if (index >= 0) bands.push(index);
  }
  if (bands.length < 12) return 0;
  bands.sort((a, b) => a - b);
  const median = bands[Math.floor(bands.length / 2)];
  const consistent = bands.filter(
    (b) => Math.abs(b - median) <= Math.max(2, median * 0.22),
  ).length;
  return consistent >= 12 ? median * step : 0;
}
export function circle(center: Point, radius: number): Point[] {
  return Array.from({ length: 32 }, (_, i) => [
    center[0] + radius * Math.cos((i * Math.PI) / 16),
    center[1] + radius * Math.sin((i * Math.PI) / 16),
  ]);
}

/** Keep one edge-connected surface. Weld duplicate STL corners by exact position. */
export function connectedSurface(
  mesh: { vertices: ArrayLike<number>; faces: ArrayLike<number> },
  faces: number[],
  anchor: number | null,
  includeLargest = false,
): number[] {
  if (faces.length < 2) return faces;
  const parent = faces.map((_, i) => i);
  const root = (i: number): number => {
    while (i !== parent[i]) {
      parent[i] = parent[parent[i]];
      i = parent[i];
    }
    return i;
  };
  const vertices = new Map<string, number>(),
    edgeFaces = new Map<string, number>(),
    weights: number[] = [];
  const vertex = (i: number) => {
    const key =
      mesh.vertices[i * 3] +
      "," +
      mesh.vertices[i * 3 + 1] +
      "," +
      mesh.vertices[i * 3 + 2];
    let id = vertices.get(key);
    if (id === undefined) {
      id = vertices.size;
      vertices.set(key, id);
    }
    return id;
  };
  const a = new Vector3(),
    b = new Vector3(),
    c = new Vector3();
  faces.forEach((face, i) => {
    const source = [
      mesh.faces[face * 3],
      mesh.faces[face * 3 + 1],
      mesh.faces[face * 3 + 2],
    ];
    const triangle = source.map(vertex);
    a.fromArray(mesh.vertices, source[0] * 3);
    b.fromArray(mesh.vertices, source[1] * 3);
    c.fromArray(mesh.vertices, source[2] * 3);
    weights.push(b.sub(a).cross(c.sub(a)).length());
    for (let j = 0; j < 3; j++) {
      const v = triangle[j],
        w = triangle[(j + 1) % 3];
      const edge = v < w ? v + "," + w : w + "," + v;
      const adjacent = edgeFaces.get(edge);
      if (adjacent === undefined) edgeFaces.set(edge, i);
      else parent[root(i)] = root(adjacent);
    }
  });
  const areas = new Map<number, number>();
  for (let i = 0; i < faces.length; i++) {
    const r = root(i);
    areas.set(r, (areas.get(r) ?? 0) + weights[i]);
  }
  if (areas.size === 1) return faces;
  // An eye anchor can be inside an excluded eyeball. In that case prefer area
  // rather than triangle count so a small finely tessellated accessory cannot dominate.
  const anchorIndex = anchor === null ? -1 : faces.indexOf(anchor);
  const largest = Array.from(areas).sort((x, y) => y[1] - x[1])[0][0];
  const keep = anchorIndex >= 0 ? root(anchorIndex) : largest;
  return faces.filter((_, i) => root(i) === keep || (includeLargest && root(i) === largest));
}

export function inside([x, y]: Point, polygon: Point[]): boolean {
  let result = false;
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i++) {
    const [ax, ay] = polygon[i],
      [bx, by] = polygon[j];
    if (ay > y !== by > y && x < ax + ((y - ay) * (bx - ax)) / (by - ay))
      result = !result;
  }
  return result;
}

export function isSimple(points: Point[]) {
  if (
    points.length < 3 ||
    points.some((p) => p.some((n) => !Number.isFinite(n)))
  )
    return false;
  const cross = (a: Point, b: Point, c: Point) =>
    (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
  const epsilon = 1e-10; // Normalised image coordinates.
  const touches = (p: Point, a: Point, b: Point) =>
    Math.abs(cross(a, b, p)) <= epsilon &&
    p[0] >= Math.min(a[0], b[0]) - epsilon &&
    p[0] <= Math.max(a[0], b[0]) + epsilon &&
    p[1] >= Math.min(a[1], b[1]) - epsilon &&
    p[1] <= Math.max(a[1], b[1]) + epsilon;
  let twiceArea = 0;
  for (let i = 0; i < points.length; i++) {
    const a = points[i],
      b = points[(i + 1) % points.length];
    if (Math.hypot(a[0] - b[0], a[1] - b[1]) <= epsilon) return false;
    twiceArea += a[0] * b[1] - a[1] * b[0];
    for (let j = i + 2; j < points.length; j++) {
      if (i === 0 && j === points.length - 1) continue;
      const c = points[j],
        d = points[(j + 1) % points.length];
      if (
        touches(a, c, d) ||
        touches(b, c, d) ||
        touches(c, a, b) ||
        touches(d, a, b)
      )
        return false;
      if (
        cross(a, b, c) * cross(a, b, d) < 0 &&
        cross(c, d, a) * cross(c, d, b) < 0
      )
        return false;
    }
  }
  return Math.abs(twiceArea) > 1e-8;
}

/** Scale uses source image widths per target viewport width. The target view is square. */
export function transfer(
  points: Point[],
  source: Point,
  target: Point,
  scale: number,
  sourceAspect: number,
  angle = 0,
): Point[] {
  const c = Math.cos(angle),
    s = Math.sin(angle);
  return points.map(([x, y]) => {
    const dx = (x - source[0]) * scale,
      dy = ((y - source[1]) * scale) / sourceAspect;
    return [target[0] + dx * c - dy * s, target[1] + dx * s + dy * c];
  });
}

export function project(point: Vector3, camera: OrthographicCamera): Point {
  const p = point.clone().project(camera);
  return [(1 + p.x) / 2, (1 - p.y) / 2];
}

export function pick(tree: MeshBVH, camera: OrthographicCamera, [x, y]: Point) {
  const ray = new Ray(
    new Vector3(2 * x - 1, 1 - 2 * y, -1).unproject(camera),
    camera.getWorldDirection(new Vector3()),
  );
  return tree.raycastFirst(ray, DoubleSide);
}

/** Reuse geometry results only within the same locked camera view. */
export interface FaceProjectionCache {
  centers: Float64Array;
  visibility: Uint8Array;
}

/** Work on visible first hits at original face centres. The same face IDs drive preview and commit. */
export function selectVisible(
  geometry: BufferGeometry,
  tree: MeshBVH,
  ids: number[],
  camera: OrthographicCamera,
  polygon: Point[],
  excluded: Set<number>,
  hole: Point[] = [],
  cache?: FaceProjectionCache,
  start = 0, end = ids.length,
): number[] {
  if (!isSimple(polygon)) return [];
  const positions = geometry.getAttribute("position"),
    index = geometry.index!;
  const xs = polygon.map((p) => p[0]),
    ys = polygon.map((p) => p[1]);
  const x0 = Math.min(...xs),
    x1 = Math.max(...xs),
    y0 = Math.min(...ys),
    y1 = Math.max(...ys);
  const a = new Vector3(),
    b = new Vector3(),
    c = new Vector3(),
    center = new Vector3(),
    screen = new Vector3();
  const visible: number[] = [];
  for (let i = start; i < end; i++) {
    if (excluded.has(ids[i])) continue;
    let x = cache?.centers[i * 2] ?? NaN;
    let y = cache?.centers[i * 2 + 1] ?? NaN;
    if (Number.isNaN(x)) {
      a.fromBufferAttribute(positions, index ? index.getX(3 * i) : 3 * i);
      b.fromBufferAttribute(positions, index ? index.getX(3 * i + 1) : 3 * i + 1);
      c.fromBufferAttribute(positions, index ? index.getX(3 * i + 2) : 3 * i + 2);
      center.copy(a).add(b).add(c).multiplyScalar(1 / 3);
      screen.copy(center).project(camera);
      x = (1 + screen.x) / 2;
      y = (1 - screen.y) / 2;
      if (cache) {
        cache.centers[i * 2] = x;
        cache.centers[i * 2 + 1] = y;
      }
    }
    if (
      x < x0 ||
      x > x1 ||
      y < y0 ||
      y > y1 ||
      !inside([x, y], polygon) ||
      inside([x, y], hole)
    )
      continue;
    let visibility = cache?.visibility[i] ?? 0;
    if (!visibility) {
      visibility = pick(tree, camera, [x, y])?.faceIndex === i ? 1 : 2;
      if (cache) cache.visibility[i] = visibility;
    }
    if (visibility === 1) visible.push(ids[i]);
  }
  return visible;
}
