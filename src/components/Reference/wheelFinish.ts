import { Triangle, Vector3 } from "three";
import type { GeometryPreviewGroup } from "./geometryPreview";
import { Finish } from "./fairingFinish";

type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };
type Frame = { along: Vector3; across: Vector3; up: Vector3 };

// Refine material labels only. The OpenSCAD wheel bands remain intact for
// component selection and editing. Tolerances are fractions of tire radius
// calibrated on the split SB-555V, independent of plate scale and wheel order.
export function refineWheelFinish(
  mesh: Mesh,
  groups: GeometryPreviewGroup[],
  labels: Uint8Array,
  frame: Frame,
  tread: GeometryPreviewGroup,
  hub: Vector3,
  radius: number,
) {
  if (!(radius > 0)) return;
  const prefix = tread.id.slice(0, tread.id.lastIndexOf(":") + 1);
  const band = (name: string) => groups.find((g) => g.id === prefix + name)?.faceIndices ?? [];
  const shoulder = band("shoulder"),
    lip = band("lip"),
    rim = band("rim"),
    web = band("web");
  if (!shoulder.length || !lip.length || !rim.length) return;
  const tri = new Triangle(),
    normal = new Vector3(),
    midpoint = new Vector3();
  const local = (v: Vector3, index: number) => {
    v.fromArray(mesh.vertices, 3 * mesh.faces[index])
      .sub(hub)
      .divideScalar(radius);
    return v.set(v.dot(frame.along), v.dot(frame.up), v.dot(frame.across));
  };
  const face = (f: number) => {
    local(tri.a, 3 * f);
    local(tri.b, 3 * f + 1);
    local(tri.c, 3 * f + 2);
  };
  const radial = (v: Vector3) => Math.hypot(v.x, v.y);
  let bead = Infinity,
    hubEdge = 0;
  for (const f of shoulder) {
    face(f);
    bead = Math.min(bead, radial(tri.a), radial(tri.b), radial(tri.c));
  }
  for (const f of web) {
    face(f);
    hubEdge = Math.max(hubEdge, radial(tri.a), radial(tri.b), radial(tri.c));
  }
  // Require evidence in every quadrant on both sides. A local spoke,
  // brake caliper or one-sided engraving is insufficient.
  const flange: number[] = [],
    walls: number[] = [],
    bevel: number[] = [],
    caps: number[] = [];
  let flangeMask = 0,
    wallMask = 0,
    bevelMask = 0,
    inner = Infinity,
    outer = 0;
  const supported = (mask: number) => mask === 0xffff;
  function inspect(f: number, kind: "rim" | "shoulder" | "lip") {
    if (!labels[f]) return;
    face(f);
    tri.getNormal(normal);
    if (!normal.lengthSq()) return;
    tri.getMidpoint(midpoint);
    const r = radial(midpoint),
      axial = Math.abs(normal.z);
    const angle = Math.atan2(midpoint.y, midpoint.x);
    const bit = 1 << ((Math.floor((angle * 4) / Math.PI) & 7) + (midpoint.z < 0 ? 8 : 0));
    if (kind === "shoulder") {
      // Only the first near-axial annulus inside the rounded sidewall.
      if (r < bead + 0.01 && axial > 0.86) {
        flange.push(f);
        flangeMask |= bit;
      }
      return;
    }
    const a = radial(tri.a),
      b = radial(tri.b),
      c = radial(tri.c);
    const span = Math.max(a, b, c) - Math.min(a, b, c);
    if (kind === "lip") {
      if (Math.abs(r - bead) < 0.01 && span < 0.01 && axial > 0.2 && axial < 0.5) {
        bevel.push(f);
        bevelMask |= bit;
      }
      return;
    }
    // Short transverse walls identify the recessed slots. Long triangles
    // running all the way across the annulus are the metal spokes.
    if (span > 0.04 || r < hubEdge + 0.4 * (bead - hubEdge) || r > bead) return;
    if (axial < 0.04) {
      walls.push(f);
      wallMask |= bit;
      const da = Math.abs(tri.a.z),
        db = Math.abs(tri.b.z),
        dc = Math.abs(tri.c.z);
      inner = Math.min(inner, da, db, dc);
      outer = Math.max(outer, da, db, dc);
    } else if (axial > 0.99) caps.push(f);
  }
  for (const f of shoulder) inspect(f, "shoulder");
  if (!supported(flangeMask)) return;
  for (const f of flange) labels[f] = Finish.Metal + 1;
  if (!web.length || hubEdge >= bead) return;
  for (const f of rim) inspect(f, "rim");
  if (!supported(wallMask) || !(outer > inner) || outer - inner > 0.05) return;
  for (const f of walls) labels[f] = Finish.Dark + 1;
  for (const f of lip) inspect(f, "lip");
  if (supported(bevelMask)) for (const f of bevel) labels[f] = Finish.Dark + 1;
  // Preserve the two exposed metal planes at the depth extrema.
  for (const f of caps) {
    face(f);
    const depth = Math.abs(tri.getMidpoint(midpoint).z);
    if (Math.abs(depth - (inner + outer) / 2) < (outer - inner) / 4) labels[f] = Finish.Dark + 1;
  }
}
