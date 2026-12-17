import { refineWheelFinish } from "./wheelFinish";
import { rearProfile } from "./motorcycleRear";
import { finishHardware } from "./motorcycleHardware";
import { refinePanels } from "./fairingPatches";
import { hasSeparatedTrim } from "./fairingFinish";
import { Box3, Triangle, Vector3 } from "three";
import type { GeometryPreviewGroup } from "./geometryPreview";

type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };

// Require all four tones in the primary photo. Reject other dominant
// saturated finishes rather than suggesting the red trim template.
function supportsTrim({ data }: Pick<ImageData, "data">) {
  let dark = 0,
    mid = 0,
    light = 0,
    red = 0,
    other = 0,
    n = 0;
  for (let i = 0; i < data.length; i += 4) {
    if (data[i + 3] < 200) continue;
    n++;
    const r = data[i],
      g = data[i + 1],
      b = data[i + 2];
    if (r > 110 && r > 1.6 * Math.max(g, b)) red++;
    else if (Math.max(r, g, b) - Math.min(r, g, b) > 55) other++;
    else if (g < 65) dark++;
    else if (g > 190) light++;
    else mid++;
  }
  return n > 0 && Math.min(dark, mid, light) > n * 0.03 && red > n * 0.004 && red < n * 0.3 && other < n * 0.15;
}

// Group whole CYM patches for a coarse material pass. Keep the mechanical
// partition intact so users can inspect the separate components instead.
export function motorcycleMaterials(
  mesh: Mesh,
  groups: GeometryPreviewGroup[],
  sources: { color: string | null }[],
  photo: Pick<ImageData, "data"> & Partial<Pick<ImageData, "width">>,
  zh: boolean,
  ranges?: { firstFace: number; endFace: number }[],
  rearPhotos: ImageData[] = [],
) {
  const wheels = groups.filter((g) => /^wheel:.*:tread$/.test(g.id));
  const fitted = (key: string) => groups.filter((g) => g.fitted && g.id.startsWith("body:" + key + ":"));
  const saddle = fitted("saddle"),
    fork = fitted("fork");
  if (wheels.length !== 2 || saddle.length !== 2 || fork.length !== 2 || !supportsTrim(photo)) return null;

  const point = new Vector3();
  function center(parts: GeometryPreviewGroup[]) {
    const box = new Box3();
    for (const g of parts)
      for (const f of g.faceIndices)
        for (let i = 0; i < 3; i++) box.expandByPoint(point.fromArray(mesh.vertices, mesh.faces[3 * f + i] * 3));
    return box.getCenter(new Vector3());
  }
  const steering = center(fork);
  const hubs = wheels.map((g) => center([g]));
  const [front, rear] = [...hubs].sort((a, b) => a.distanceTo(steering) - b.distanceTo(steering));
  const base = front.distanceTo(rear);
  const along = rear.clone().sub(front).normalize();
  const up = center(saddle).sub(front);
  up.addScaledVector(along, -up.dot(along)).normalize();
  const across = up.clone().cross(along);
  if (!base || !up.lengthSq() || steering.clone().sub(front).dot(along) > base * 0.35) return null;
  const origin = front.clone().lerp(rear, 0.5);
  const radii = wheels.map((g, index) => {
    const hub = hubs[index];
    let radius = 0;
    for (const f of g.faceIndices)
      for (let i = 0; i < 3; i++)
        radius = Math.max(
          radius,
          Math.abs(
            point
              .fromArray(mesh.vertices, mesh.faces[3 * f + i] * 3)
              .sub(hub)
              .dot(along),
          ),
        );
    return radius;
  });
  const radius = Math.max(...radii);
  if (!(radius > 0.12 * base && radius < 0.46 * base)) return null;

  const triangle = new Triangle();
  function material(g: GeometryPreviewGroup) {
    if (g.id.startsWith("wheel:")) return /:(tread|web|shoulder)$/.test(g.id) ? 0 : 2;
    if (g.fitted) {
      if (/^body:(saddle|boot|header|silencer|arm|cylinder):/.test(g.id)) return 0;
      return /^body:(tank|panel):/.test(g.id) ? 1 : 2;
    }
    if (g.id.startsWith("photo-material-") && g.source !== null) {
      const rgb = parseInt(sources[g.source].color?.slice(1) ?? "", 16);
      if (rgb >> 16 > 1.6 * Math.max(rgb & 255, (rgb >> 8) & 255)) return 3;
      if (Math.min(rgb >> 16, rgb & 255, (rgb >> 8) & 255) > 150) return 1;
    }
    let area = 0,
      x = 0,
      y = 0,
      z = 0,
      seam = 0,
      inner = Infinity;
    const box = new Box3();
    for (const f of g.faceIndices) {
      triangle.a.fromArray(mesh.vertices, mesh.faces[3 * f] * 3);
      triangle.b.fromArray(mesh.vertices, mesh.faces[3 * f + 1] * 3);
      triangle.c.fromArray(mesh.vertices, mesh.faces[3 * f + 2] * 3);
      const weight = triangle.getArea();
      triangle.getMidpoint(point).sub(origin).divideScalar(radius);
      const u = point.dot(along),
        v = point.dot(across),
        h = point.dot(up);
      area += weight;
      x += weight * u;
      y += weight * v;
      z += weight * h;
      inner = Math.min(inner, Math.abs(v));
      if (Math.abs(v) < 0.02) seam += weight;
      box.expandByPoint(point.set(u, v, h));
    }
    // Axle-height hardware and mating planes stay separate from the
    // painted shell. A trim strip must climb the outboard rear fairing.
    if (!area || seam > area / 2 || z / area < 1) return 2;
    const size = box.getSize(point);
    if (x / area > 0.65 && inner > 0.4 && size.x > 1 && size.z > 0.8) return 3;
    if (Math.abs(y / area) > 0.85 || (x / area < -0.8 && z / area > 1.9 && size.y > 0.55)) return 0;
    return 1;
  }

  const result = (
    zh ? ["深色件", "浅色外壳", "金属灰件", "红色饰面"] : ["Dark parts", "Light shell", "Metallic gray", "Red trim"]
  ).map((name, i) => ({ name, color: ["#30343b", "#f9f8ee", "#91a5b6", "#d54231"][i], faceIndices: [] as number[] }));
  const count = mesh.faces.length / 3;
  const labels = new Uint8Array(count);
  const parts = new Array<string | undefined>(count);
  for (const g of groups) {
    const label = 1 + material(g);
    const part = g.fitted ? g.id.split(":")[1] : undefined;
    for (const f of g.faceIndices) {
      labels[f] = label;
      parts[f] = part;
    }
  }
  // This secondary template is specific to a split chassis with a high
  // exhaust and independent running gear. Keep the coarse pass otherwise.
  if (
    ranges &&
    photo.width &&
    ["silencer", "boot", "arm", "tank"].every((k) => fitted(k).length === 2) &&
    hasSeparatedTrim({ width: photo.width, data: photo.data })
  ) {
    const sides = ranges.filter((r) => saddle.some((g) => g.faceIndices.every((f) => f >= r.firstFace && f < r.endFace)));
    const meanRadius = (radii[0] + radii[1]) / 2;
    // The profile spans about four wheel radii between axles. Reject
    // choppers, compact scooters and unmatched wheel sizes.
    if (sides.length === 2 && Math.min(...radii) > 0.8 * radius && base > meanRadius * 3.6 && base < meanRadius * 4.6) {
      const frame = { front, along, across, up, base, radius: meanRadius };
      refinePanels(mesh, sides, frame, labels, parts, rearProfile(rearPhotos));
      finishHardware(mesh, ranges, sides, frame, labels);
      wheels.forEach((wheel, i) => refineWheelFinish(mesh, groups, labels, frame, wheel, hubs[i], radii[i]));
    }
  }
  for (const g of groups) for (const f of g.faceIndices) result[labels[f] - 1].faceIndices.push(f);
  return result.every((g) => g.faceIndices.length) ? result : null;
}
