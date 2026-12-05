import { inside, isSimple, type Point } from "./referenceGeometry";

export interface MarkingFit { contour: Point[]; faceIndices: number[] }

// A separately modelled marking ends before the search window does. A painted
// cheek continues past that window and must retain the reference contour.
export async function fitIsolatedMarking(
  contour: Point[], initial: number[], eye: Point,
  selectConnected: (window: Point[], seed: number) => number[] | Promise<number[]>,
  projectCenter: (face: number) => Point,
): Promise<MarkingFit | null> {
  if (initial.length < 24 || !inside(eye, contour)) return null;
  const x = contour.reduce((s, p) => s + p[0], 0) / contour.length;
  const y = contour.reduce((s, p) => s + p[1], 0) / contour.length;
  const grow = (k: number): Point[] => contour.map(([u, v]) => [x + (u - x) * k, y + (v - y) * k]);
  const search = grow(2.6), margin = grow(2.4);
  const seed = initial[Math.floor(initial.length / 2)];
  const faces = await selectConnected(search, seed);
  if (faces.length < initial.length || faces.length > initial.length * 3) return null;
  const selected = new Set(faces);
  if (!initial.every(face => selected.has(face))) return null;
  const points: Point[] = [];
  for (const face of faces) {
    const p = projectCenter(face);
    if (p.some(value => value <= 0 || value >= 1) || !inside(p, margin)) return null;
    points.push(p);
  }
  // Trace the outer rim independently of mesh density by taking its furthest
  // sample in each angular sector. A complete rim must surround this eye.
  const sectors = 32, radii = new Float64Array(sectors), rim: Point[] = new Array(sectors);
  for (const p of points) {
    const dx = p[0] - x, dy = p[1] - y;
    const j = Math.min(sectors - 1, Math.floor((Math.atan2(dy, dx) + Math.PI) * sectors / (2 * Math.PI)));
    const r = dx * dx + dy * dy;
    if (r > radii[j]) { radii[j] = r; rim[j] = p; }
  }
  if (radii.some(r => r === 0) || !isSimple(rim) || !inside(eye, rim)) return null;
  return { faceIndices: faces, contour: rim };
}
