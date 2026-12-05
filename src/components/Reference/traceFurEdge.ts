import { inside, isSimple, type Point } from "./referenceGeometry";

// Follow a dark-to-light edge around an existing outline. Skip concave shapes
// with multiple crossings on one ray and arcs that leave the reference image.
export function traceFurEdge(contour: Point[], image: ImageData): Point[] | undefined {
  const { width, height, data } = image;
  const ring = contour.map(([x, y]) => [x * width, y * height] as Point);
  const cx = ring.reduce((sum, p) => sum + p[0], 0) / ring.length;
  const cy = ring.reduce((sum, p) => sum + p[1], 0) / ring.length;
  if (!inside([cx, cy], ring)) return;
  const rays = 32, steps = 36;
  const scales = Array.from({ length: steps }, (_, i) => 0.53 + 0.99 * i / (steps - 1));
  const raysXY: Point[] = [], radii: number[] = [];
  for (let i = 0; i < rays; i++) {
    const angle = 2 * Math.PI * (i + 0.5) / rays;
    const dx = Math.cos(angle), dy = Math.sin(angle);
    const distances: number[] = [];
    for (let j = 0; j < ring.length; j++) {
      const [ax, ay] = ring[j], [bx, by] = ring[(j + 1) % ring.length];
      const ex = bx - ax, ey = by - ay, det = dx * ey - dy * ex;
      if (Math.abs(det) < 1e-8) continue;
      const t = ((ax - cx) * ey - (ay - cy) * ex) / det;
      const u = ((ax - cx) * dy - (ay - cy) * dx) / det;
      if (t > 0 && u >= 0 && u < 1) distances.push(t);
    }
    if (distances.length !== 1) return;
    raysXY.push([dx, dy]);
    radii.push(distances[0]);
  }
  const sampleDistance = Math.max(1.5, 0.085 * radii.reduce((a, b) => a + b, 0) / rays);
  const strengths = raysXY.map(([dx, dy], ray) => {
    const tone = (distance: number) => {
      const x = Math.round(cx + dx * distance), y = Math.round(cy + dy * distance);
      if (x < 0 || x >= width || y < 0 || y >= height) return NaN;
      const k = 4 * (y * width + x);
      if (data[k + 3] < 160) return NaN;
      return 0.2126 * data[k] + 0.7152 * data[k + 1] + 0.0722 * data[k + 2];
    };
    return scales.map(scale => {
      const r = radii[ray] * scale;
      const contrast = (tone(r + sampleDistance) + tone(r + 1.6 * sampleDistance)
        - tone(r - sampleDistance) - tone(r - 1.6 * sampleDistance)) / 200;
      return Number.isFinite(contrast) ? Math.max(-0.15, Math.min(1.15, contrast)) : -Infinity;
    });
  });
  const values = strengths.map(row => row.map((edge, i) =>
    edge - 0.5 * (scales[i] - 1) ** 2 - 0.07 * Math.abs(scales[i] - 1)));
  // Anchor the closed path at its strongest transition. The continuity cost
  // prevents isolated highlights and the inner eyelid from attracting one ray.
  let first = 0, start = 0;
  for (let i = 0; i < rays; i++) for (let j = 0; j < steps; j++)
    if (values[i][j] > values[first][start]) { first = i; start = j; }
  const penalty = scales.map(a => scales.map(b => 2.1 * Math.abs(a - b) + 4 * (a - b) ** 2));
  let prev = new Float64Array(steps).fill(-Infinity);
  prev[start] = values[first][start];
  const parents = Array.from({ length: rays }, () => new Uint8Array(steps));
  for (let t = 1; t < rays; t++) {
    const now = new Float64Array(steps).fill(-Infinity), i = (first + t) % rays;
    for (let j = 0; j < steps; j++) for (let k = 0; k < steps; k++) {
      const score = prev[k] + values[i][j] - penalty[k][j];
      if (score > now[j]) { now[j] = score; parents[t][j] = k; }
    }
    prev = now;
  }
  const ends = prev.map((v, j) => v - penalty[j][start]);
  const best = Math.max(...ends);
  if (!Number.isFinite(best)) return;
  let j = ends.indexOf(best), supported = 0;
  const result: Point[] = Array(rays);
  for (let t = rays - 1; t >= 0; t--) {
    const i = (t + first) % rays, r = radii[i] * scales[j];
    result[i] = [(cx + raysXY[i][0] * r) / width, (cy + raysXY[i][1] * r) / height];
    if (strengths[i][j] > 0.25) supported++;
    j = parents[t][j];
  }
  return supported >= Math.ceil(rays * 0.6) && isSimple(result) ? result : undefined;
}
