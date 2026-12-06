import { inside, isSimple, type Point } from "./referenceGeometry";
import type { DetailMask } from "./referenceDetailRegistration";

export interface ReferenceDetailOutline {
  contour: Point[];
  anchor: Point;
}

const MAX_VERTICES = 96;
const MIN_AREA = 12;
// Area budgets are measured in the input raster, independent of outline scale.
const MAX_STRAY_FRACTION = 0.025;
const MAX_HOLE_FRACTION = 0.015;
const MAX_SWEPT_FRACTION = 0.055;

interface MainArea {
  x: number;
  y: number;
  width: number;
  height: number;
  pixels: Uint8Array;
  count: number;
  total: number;
}

function mainArea({ width, height, pixels }: DetailMask): MainArea | null {
  if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) ||
      width < 1 || height < 1 || pixels.length !== width * height) return null;
  const component = new Uint32Array(pixels.length);
  const queue = new Uint32Array(pixels.length);
  let largest = { id: 0, count: 0, left: 0, top: 0, right: 0, bottom: 0 };
  let total = 0;
  let id = 0;
  for (let seed = 0; seed < pixels.length; seed++) {
    if (pixels[seed] === 0 || component[seed]) continue;
    id++;
    queue[0] = seed;
    component[seed] = id;
    let size = 1;
    let left = width, top = height, right = 0, bottom = 0;
    function enqueue(index: number) {
      if (pixels[index] === 0 || component[index]) return;
      component[index] = id;
      queue[size++] = index;
    }
    for (let i = 0; i < size; i++) {
      const index = queue[i];
      const x = index % width;
      const y = Math.floor(index / width);
      left = Math.min(left, x);
      right = Math.max(right, x + 1);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y + 1);
      if (x > 0) enqueue(index - 1);
      if (x + 1 < width) enqueue(index + 1);
      if (y > 0) enqueue(index - width);
      if (y + 1 < height) enqueue(index + width);
    }
    total += size;
    if (size > largest.count) largest = { id, count: size, left, top, right, bottom };
  }
  if (largest.count < MIN_AREA || total - largest.count > Math.max(2, largest.count * MAX_STRAY_FRACTION)) {
    return null;
  }
  const cropWidth = largest.right - largest.left;
  const cropHeight = largest.bottom - largest.top;
  const crop = new Uint8Array(cropWidth * cropHeight);
  for (let y = 0; y < cropHeight; y++) {
    for (let x = 0; x < cropWidth; x++) {
      crop[y * cropWidth + x] = Number(component[(y + largest.top) * width + x + largest.left] === largest.id);
    }
  }
  return { x: largest.left, y: largest.top, width: cropWidth, height: cropHeight,
    pixels: crop, count: largest.count, total };
}

// Marching squares edge pairs clockwise from the top. Saddle cells keep
// diagonally adjacent foreground pixels disconnected, as in mainArea.
const EDGE_PAIRS = [
  [], [3, 0], [0, 1], [3, 1], [1, 2], [3, 0, 1, 2], [0, 2], [3, 2],
  [2, 3], [0, 2], [0, 1, 2, 3], [1, 2], [1, 3], [0, 1], [0, 3], [],
];

function traceLoops({ width, height, pixels }: MainArea): Point[][] {
  const stride = 2 * width + 1;
  const neighbors = new Map<number, number[]>();
  function connect(a: number, b: number) {
    const edge = neighbors.get(a);
    if (edge) edge.push(b);
    else neighbors.set(a, [b]);
  }
  const at = (x: number, y: number) => x >= 0 && x < width && y >= 0 && y < height
    ? pixels[y * width + x] : 0;
  for (let y = -1; y < height; y++) {
    for (let x = -1; x < width; x++) {
      const bits = at(x, y) | at(x + 1, y) << 1 | at(x + 1, y + 1) << 2 | at(x, y + 1) << 3;
      const pairs = EDGE_PAIRS[bits];
      if (pairs.length === 0) continue;
      const upperLeft = (2 * y + 1) * stride + 2 * x + 1;
      const vertices = [upperLeft + 1, upperLeft + stride + 2, upperLeft + 2 * stride + 1, upperLeft + stride];
      for (let i = 0; i < pairs.length; i += 2) {
        const a = vertices[pairs[i]], b = vertices[pairs[i + 1]];
        connect(a, b);
        connect(b, a);
      }
    }
  }
  const loops: Point[][] = [];
  while (neighbors.size) {
    const first = neighbors.keys().next().value!;
    const loop: Point[] = [];
    let previous = -1;
    let current = first;
    do {
      const edges = neighbors.get(current);
      if (edges?.length !== 2) return [];
      neighbors.delete(current);
      loop.push([current % stride / 2, Math.floor(current / stride) / 2]);
      const next = edges[0] === previous ? edges[1] : edges[0];
      previous = current;
      current = next;
    } while (current !== first);
    loops.push(loop);
  }
  return loops;
}

function area(loop: Point[]) {
  let twiceArea = 0;
  for (let i = 0; i < loop.length; i++) {
    const [x, y] = loop[i], [nx, ny] = loop[(i + 1) % loop.length];
    twiceArea += x * ny - y * nx;
  }
  return Math.abs(twiceArea) / 2;
}

function removeStraightPoints(loop: Point[]): Point[] {
  return loop.filter(([x, y], i) => {
    const [ax, ay] = loop[(i + loop.length - 1) % loop.length];
    const [bx, by] = loop[(i + 1) % loop.length];
    return (x - ax) * (by - y) !== (y - ay) * (bx - x);
  });
}

function segmentDistance([x, y]: Point, [ax, ay]: Point, [bx, by]: Point): number {
  const dx = bx - ax, dy = by - ay;
  const u = Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy || 1)));
  return (x - ax - dx * u) ** 2 + (y - ay - dy * u) ** 2;
}

function simplify(loop: Point[], tolerance: number): Point[] {
  const [x, y] = loop[0];
  let opposite = 1;
  let farthest = 0;
  for (let i = 1; i < loop.length; i++) {
    const extent = (loop[i][0] - x) ** 2 + (loop[i][1] - y) ** 2;
    if (extent > farthest) {
      farthest = extent;
      opposite = i;
    }
  }
  const closed = [...loop, loop[0]];
  const keep = new Uint8Array(loop.length);
  keep[0] = keep[opposite] = 1;
  const open = [[0, opposite], [opposite, loop.length]];
  while (open.length) {
    const [a, b] = open.pop()!;
    let point = -1;
    let error = tolerance * tolerance;
    for (let i = a + 1; i < b; i++) {
      const distance = segmentDistance(closed[i], closed[a], closed[b]);
      if (distance > error) {
        point = i;
        error = distance;
      }
    }
    if (point < 0) continue;
    keep[point] = 1;
    open.push([a, point], [point, b]);
  }
  return loop.filter((_, i) => keep[i]);
}

function rasterize(loop: Point[], { width, height }: MainArea): Uint8Array {
  const pixels = new Uint8Array(width * height);
  for (let y = 0; y < height; y++) {
    const row = y + 0.5;
    const intersections: number[] = [];
    for (let i = 0; i < loop.length; i++) {
      const [x0, y0] = loop[i], [x1, y1] = loop[(i + 1) % loop.length];
      if (y0 > row !== y1 > row) intersections.push(x0 + (row - y0) * (x1 - x0) / (y1 - y0));
    }
    intersections.sort((a, b) => a - b);
    for (let i = 0; i + 1 < intersections.length; i += 2) {
      const start = Math.max(0, Math.ceil(intersections[i] - 0.5));
      const end = Math.min(width, Math.ceil(intersections[i + 1] - 0.5));
      pixels.fill(1, y * width + start, y * width + end);
    }
  }
  return pixels;
}

/** Anchor in the intersection, away from the evidence and simplified edges. */
function findAnchor(shape: MainArea, polygon: Uint8Array): Point | null {
  const { width, height, pixels } = shape;
  const stride = width + 2;
  const distance = new Uint16Array(stride * (height + 2));
  for (let y = 1; y <= height; y++) {
    for (let x = 1; x <= width; x++) {
      const source = (y - 1) * width + x - 1;
      if (!pixels[source] || !polygon[source]) continue;
      const i = y * stride + x;
      distance[i] = Math.min(distance[i - 1] + 3, distance[i - stride] + 3,
        distance[i - stride - 1] + 4, distance[i - stride + 1] + 4);
    }
  }
  let best = 3;
  let anchor: Point | null = null;
  for (let y = height; y > 0; y--) {
    for (let x = width; x > 0; x--) {
      const i = y * stride + x;
      if (distance[i] === 0) continue;
      distance[i] = Math.min(distance[i], distance[i + 1] + 3, distance[i + stride] + 3,
        distance[i + stride - 1] + 4, distance[i + stride + 1] + 4);
      if (distance[i] > best) {
        best = distance[i];
        anchor = [x - 0.5, y - 0.5];
      }
    }
  }
  return anchor;
}

/** Converts a projected material mask to one editable, concave exterior in locked-image coordinates. */
export function traceReferenceDetailOutline(mask: DetailMask): ReferenceDetailOutline | null {
  const shape = mainArea(mask);
  if (!shape) return null;
  const [exterior, ...holes] = traceLoops(shape).map(loop => ({ loop, area: area(loop) }))
    .sort((a, b) => b.area - a.area);
  if (!exterior || holes.reduce((sum, hole) => sum + hole.area, 0) > Math.max(2, shape.count * MAX_HOLE_FRACTION)) {
    return null;
  }
  const corners = removeStraightPoints(exterior.loop);
  const normalize = ([x, y]: Point): Point => [(x + shape.x) / mask.width, (y + shape.y) / mask.height];
  for (const tolerance of [0, 0.48, 0.72, 1.06, 1.5, 2.1, 3, 4.3, 6.1]) {
    const loop = tolerance === 0 ? corners : simplify(corners, tolerance);
    if (loop.length > MAX_VERTICES || loop.length < 3) continue;
    const contour = loop.map(normalize);
    if (!isSimple(contour)) continue;

    const polygon = rasterize(loop, shape);
    let swept = shape.total - shape.count;
    for (let i = 0; i < polygon.length; i++) swept += Number(polygon[i] !== shape.pixels[i]);
    if (swept > Math.max(3, shape.total * MAX_SWEPT_FRACTION)) continue;
    const core = findAnchor(shape, polygon);
    if (!core) continue;
    const anchor = normalize(core);
    if (inside(anchor, contour)) return { contour, anchor };
  }
  return null;
}
