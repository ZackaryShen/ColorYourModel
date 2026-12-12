import { Vector3 } from "three";
import { bandFaces, bandTemplate, type BandFrame, type BandMesh, type Point } from "./band";

export type RimReferencePixels = Pick<ImageData, "width" | "height" | "data">;

interface RimPhoto {
  image: number;
  depth: number;
  stripePoint: [number, number];
  bodyPoint: [number, number];
  stripe: Point;
  body: Point;
}

function median(values: number[]) {
  return values.sort((a, b) => a - b)[Math.floor(values.length / 2)];
}

function photoBand({ width, height, data }: RimReferencePixels, diameter: number, modelHeight: number, image: number): RimPhoto | null {
  if (width < 32 || height < 32) return null;
  const point = (x: number, y: number): Point => {
    const i = 4 * (y * width + x);
    return [data[i], data[i + 1], data[i + 2]];
  };
  const corners: [number, number][] = [[0, 0], [width - 1, 0], [0, height - 1], [width - 1, height - 1]];
  const transparent = corners.every(([x, y]) => data[4 * (y * width + x) + 3] < 32);
  const background = point(0, 0);
  if (!transparent && !corners.every(([x,y]) => distance(point(x,y), background) < 24)) return null;
  const mask = new Uint8Array(width * height);
  let left = width, right = 0, top = height, bottom = 0;
  for (let i = 0; i < mask.length; i++) {
    const j = 4 * i;
    if (data[j + 3] < 160) continue;
    if (!transparent && Math.hypot(
      data[j] - background[0], data[j + 1] - background[1], data[j + 2] - background[2],
    ) < 27) continue;
    mask[i] = 1;
    const x = i % width, y = Math.floor(i / width);
    left = Math.min(left, x);
    right = Math.max(right, x);
    top = Math.min(top, y);
    bottom = Math.max(bottom, y);
  }
  const span = right - left + 1;
  if (span < 40 || left === 0 || right === width - 1 || top === 0 || bottom === height - 1 ||
      bottom - top < 0.5 * modelHeight / diameter * span) return null;

  const slices: { depth: number; x: number; y: number; bodyY: number }[] = [];
  for (let column = -8; column <= 8; column++) {
    const x = Math.round((left + right) / 2 + span * column / 100);
    let run = 0, longest = 0, end = 0;
    for (let y = top; y <= bottom; y++) {
      const i = y * width + x, j = 4 * i;
      if (mask[i] && Math.max(data[j], data[j+1], data[j+2]) - Math.min(data[j], data[j+1], data[j+2]) >= 46) {
        run++;
        if (run > longest) { longest = run; end = y; }
      } else {
        run = 0;
      }
    }
    const first = end - longest + 1;
    // The projected lip is an ellipse. Its front-to-back height estimates the
    // axial foreshortening, while horizontal size still measures the diameter.
    const slope = (first - top) / span;
    if (longest < 3 || longest > 0.18 * span || slope < 0 || slope > 0.65 ||
        end + longest >= bottom) continue;
    const depth = diameter * longest / (span * Math.sqrt(1 - slope * slope));
    const bodyY = Math.round((end + bottom) / 2);
    const body = point(x, bodyY);
    if (!mask[bodyY * width + x] || Math.max(...body) - Math.min(...body) > 32) continue;
    slices.push({ depth, x, y: Math.round((first + end) / 2), bodyY });
  }
  if (slices.length < 14) return null;
  const depth = median(slices.map(s => s.depth));
  if (depth > modelHeight * 0.22 || slices.some(s => Math.abs(s.depth - depth) > 0.25 * depth)) return null;
  const sample = slices[Math.floor(slices.length / 2)];
  return {
    image, depth,
    stripePoint: [sample.x / width, sample.y / height],
    bodyPoint: [sample.x / width, sample.bodyY / height],
    stripe: point(sample.x, sample.y), body: point(sample.x, sample.bodyY),
  };
}

function distance(a: Point, b: Point) {
  return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
}

function fitVessel(mesh: BandMesh): { frame: BandFrame; height: number; anchor: number } | null {
  const lo = new Vector3(Infinity, Infinity, Infinity), hi = new Vector3(-Infinity, -Infinity, -Infinity);
  const p = new Vector3();
  for (let i = 0; i < mesh.vertices.length; i += 3) {
    p.fromArray(mesh.vertices, i);
    lo.min(p); hi.max(p);
  }
  const bounds = hi.clone().sub(lo);
  const extent = Math.max(bounds.x, bounds.y, bounds.z);
  if (!Number.isFinite(extent) || extent <= 0) return null;
  const tolerance = extent * .001;
  const profiles: { frame: BandFrame; height: number; anchor: number }[] = [];
  for (let axis = 0; axis < 3; axis++) for (const sign of [-1, 1]) {
    const boundary = (sign > 0 ? hi : lo).getComponent(axis);
    const a = (axis + 1) % 3, b = (axis + 2) % 3;
    const z = new Vector3().setComponent(axis, sign);
    const x = new Vector3().setComponent(a, 1), y = z.clone().cross(x);
    const rim: Point[] = [];
    const rimLo = new Vector3(Infinity, Infinity, Infinity);
    const rimHi = new Vector3(-Infinity, -Infinity, -Infinity);
    for (let i = 0; i < mesh.vertices.length; i += 3) {
      p.fromArray(mesh.vertices, i);
      if (Math.abs(p.getComponent(axis) - boundary) > tolerance) continue;
      rimLo.min(p);
      rimHi.max(p);
      rim.push(p.toArray() as Point);
    }
    if (rim.length < 24) continue;
    const center = rimLo.clone().lerp(rimHi, .5).setComponent(axis, boundary);
    const uv = rim.map(point => p.fromArray(point).sub(center).toArray());
    const distances = uv.map(q => Math.hypot(q[a], q[b]));
    let radius = 0, inner = Infinity;
    for (const distance of distances) {
      radius = Math.max(radius, distance);
      inner = Math.min(inner, distance);
    }
    const height = bounds.getComponent(axis);
    if (inner < radius * .68 || radius - inner < 2 * tolerance || height < .65 * radius) continue;
    const innerSectors = new Set<number>(), outerSectors = new Set<number>();
    for (let i = 0; i < uv.length; i++) {
      const angle = Math.atan2(uv[i][b], uv[i][a]);
      const sector = Math.floor((angle / Math.PI + 1) * 8) % 16;
      if (Math.abs(distances[i] - inner) <= radius * .016) innerSectors.add(sector);
      if (Math.abs(distances[i] - radius) <= radius * .016) outerSectors.add(sector);
    }
    if (innerSectors.size < 14 || outerSectors.size < 14) continue;
    const anchor = findOuterWall(mesh, center, z, radius);
    if (anchor >= 0) profiles.push({ frame: { center, x, y, z, radius }, height, anchor });
  }
  return profiles.length === 1 ? profiles[0] : null;
}

function findOuterWall(mesh: BandMesh, center: Vector3, z: Vector3, radius: number) {
  const a = new Vector3(), b = new Vector3(), c = new Vector3(), p = new Vector3(), normal = new Vector3();
  for (let i = 0; i < mesh.faces.length; i += 3) {
    a.fromArray(mesh.vertices, 3 * mesh.faces[i]);
    b.fromArray(mesh.vertices, 3 * mesh.faces[i + 1]);
    c.fromArray(mesh.vertices, 3 * mesh.faces[i + 2]);
    p.copy(a).add(b).add(c).multiplyScalar(1/3).sub(center);
    const depth = -p.dot(z);
    if (depth <= radius * .006 || depth > radius * .15) continue;
    p.addScaledVector(z, depth);
    if (p.length() < radius * .94) continue;
    normal.subVectors(b, a).cross(c.sub(a)).normalize();
    if (normal.dot(p.normalize()) > .85) return i / 3;
  }
  return -1;
}

export async function findReferenceRimBand(
  mesh: BandMesh, images: RimReferencePixels[], render: (source: string) => Promise<string>,
) {
  const geometry = fitVessel(mesh);
  if (!geometry) return null;
  const { frame, height, anchor } = geometry;
  const observations = images.flatMap((img, i) => photoBand(img, 2 * frame.radius, height, i + 1) ?? []);
  if (!observations.length) return null;
  const depth = median(observations.map(s => s.depth));
  const reference = observations[0];
  if (observations.some(s => Math.abs(s.depth - depth) > .22 * depth ||
      distance(s.stripe, reference.stripe) > 75)) return null;
  const band = bandFaces(mesh, frame, await render(bandTemplate(frame.radius, depth, 0)), anchor, new Set());
  if (!band.length) return null;
  const inBand = new Set(band);
  const body = Array.from({ length: mesh.faces.length / 3 }, (_, i) => i).filter(i => !inBand.has(i));
  return { band, body, depth, reference };
}
