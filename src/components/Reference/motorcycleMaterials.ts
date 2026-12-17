import { Box3, Triangle, Vector3 } from "three";
import type { GeometryPreviewGroup } from "./geometryPreview";

type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };

// Require all four tones in the primary photo. Reject other dominant
// saturated finishes rather than suggesting the red trim template.
function supportsTrim({ data }: Pick<ImageData, "data">) {
  let dark = 0, mid = 0, light = 0, red = 0, other = 0, n = 0;
  for (let i = 0; i < data.length; i += 4) {
    if (data[i + 3] < 200) continue;
    n++;
    const r = data[i], g = data[i + 1], b = data[i + 2];
    if (r > 110 && r > 1.6 * Math.max(g, b)) red++;
    else if (Math.max(r,g,b) - Math.min(r,g,b) > 55) other++;
    else if (g < 65) dark++;
    else if (g > 190) light++;
    else mid++;
  }
  return n > 0 && Math.min(dark,mid,light) > n * .03 && red > n * .004 &&
    red < n * .3 && other < n * .15;
}

// Group whole CYM patches for a coarse material pass. Keep the mechanical
// partition intact so users can inspect the separate components instead.
export function motorcycleMaterials(
  mesh: Mesh, groups: GeometryPreviewGroup[], sources: {color: string | null}[],
  photo: Pick<ImageData, "data">, zh: boolean,
) {
  const wheels = groups.filter(g => /^wheel:.*:tread$/.test(g.id));
  const fitted = (key: string) => groups.filter(g => g.fitted && g.id.startsWith("body:" + key + ":"));
  const saddle = fitted("saddle"), fork = fitted("fork");
  if (wheels.length !== 2 || saddle.length !== 2 || fork.length !== 2 || !supportsTrim(photo)) return null;

  const point = new Vector3();
  function center(parts: GeometryPreviewGroup[]) {
    const box = new Box3();
    for (const g of parts) for (const f of g.faceIndices)
      for (let i = 0; i < 3; i++) box.expandByPoint(point.fromArray(mesh.vertices, mesh.faces[3*f+i]*3));
    return box.getCenter(new Vector3());
  }
  const steering = center(fork);
  const [front,rear] = wheels.map(g => center([g])).sort((a,b) => a.distanceTo(steering) - b.distanceTo(steering));
  const base = front.distanceTo(rear);
  const along = rear.clone().sub(front).normalize();
  const up = center(saddle).sub(front);
  up.addScaledVector(along, -up.dot(along)).normalize();
  const across = up.clone().cross(along);
  if (!base || !up.lengthSq() || steering.clone().sub(front).dot(along) > base * .35) return null;
  const origin = front.clone().lerp(rear, .5);
  let radius = 0;
  wheels.forEach(g => {
    const hub = center([g]);
    for (const f of g.faceIndices) for (let i = 0; i < 3; i++)
      radius = Math.max(radius, Math.abs(point.fromArray(mesh.vertices, mesh.faces[3*f+i]*3).sub(hub).dot(along)));
  });
  if (!(radius > .12 * base && radius < .46 * base)) return null;

  const triangle = new Triangle();
  function material(g: GeometryPreviewGroup) {
    if (g.id.startsWith("wheel:")) return /:(tread|web|shoulder)$/.test(g.id) ? 0 : 2;
    if (g.fitted) {
      if (/^body:(saddle|boot|header|silencer|arm|cylinder):/.test(g.id)) return 0;
      return /^body:(tank|panel):/.test(g.id) ? 1 : 2;
    }
    if (g.id.startsWith("photo-material-") && g.source !== null) {
      const rgb = parseInt(sources[g.source].color?.slice(1) ?? "",16);
      if (rgb >> 16 > 1.6 * Math.max(rgb & 255, (rgb >> 8) & 255)) return 3;
      if (Math.min(rgb >> 16,rgb & 255,(rgb >> 8) & 255) > 150) return 1;
    }
    let area = 0, x = 0, y = 0, z = 0, seam = 0, inner = Infinity;
    const box = new Box3();
    for (const f of g.faceIndices) {
      triangle.a.fromArray(mesh.vertices, mesh.faces[3*f]*3);
      triangle.b.fromArray(mesh.vertices, mesh.faces[3*f+1]*3);
      triangle.c.fromArray(mesh.vertices, mesh.faces[3*f+2]*3);
      const weight = triangle.getArea();
      triangle.getMidpoint(point).sub(origin).divideScalar(radius);
      const u = point.dot(along), v = point.dot(across), h = point.dot(up);
      area += weight;
      x += weight*u;
      y += weight*v;
      z += weight*h;
      inner = Math.min(inner, Math.abs(v));
      if (Math.abs(v) < .02) seam += weight;
      box.expandByPoint(point.set(u,v,h));
    }
    // Axle-height hardware and mating planes stay separate from the
    // painted shell. A trim strip must climb the outboard rear fairing.
    if (!area || seam > area/2 || z/area < 1) return 2;
    const size = box.getSize(point);
    if (x/area > .65 && inner > .4 && size.x > 1 && size.z > .8) return 3;
    if (Math.abs(y/area) > .85 || (x/area < -.8 && z/area > 1.9 && size.y > .55)) return 0;
    return 1;
  }

  const result = (zh ? ["深色件","浅色外壳","金属灰件","红色饰面"] :
    ["Dark parts","Light shell","Metallic gray","Red trim"]).map((name,i) =>
      ({name, color: ["#30343b","#f9f8ee","#91a5b6","#d54231"][i], faceIndices: [] as number[]}));
  for (const g of groups) {
    const dst = result[material(g)].faceIndices;
    for (const f of g.faceIndices) dst.push(f);
  }
  return result.every(g => g.faceIndices.length) ? result : null;
}
