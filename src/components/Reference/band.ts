import { DoubleSide, Ray, Vector3 } from "three";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import { MeshBVH } from "three-mesh-bvh";
import { connectedSurface } from "./referenceGeometry";
import type { MeshData } from "../../types/mesh";

export type Point = [number, number, number];
export interface BandFrame {
  center: Vector3;
  x: Vector3;
  y: Vector3;
  z: Vector3;
  radius: number;
}
export function fitBand(points: Point[]): BandFrame {
  if (points.length !== 4)
    throw Error("Select three rim points and one outer-wall point.");
  const [a, b, c, wall] = points.map((p) => new Vector3(...p));
  const ab = b.clone().sub(a),
    ac = c.clone().sub(a);
  const normal = new Vector3().crossVectors(ab, ac);
  const area = normal.lengthSq();
  if (area < 1e-12 || area < 1e-5 * ab.lengthSq() * ac.lengthSq())
    throw Error("Use three well-spaced points around the rim.");
  const offset = ac
    .clone()
    .cross(normal)
    .multiplyScalar(ab.lengthSq())
    .add(normal.clone().cross(ab).multiplyScalar(ac.lengthSq()))
    .divideScalar(2 * area);
  const center = a.clone().add(offset),
    radius = offset.length();
  const z = normal.normalize(),
    marker = wall.clone().sub(center);
  if (Math.abs(marker.dot(z)) < radius * 0.005)
    throw Error("Select the outer wall below the rim plane.");
  if (marker.dot(z) > 0) z.negate();
  const x = marker.addScaledVector(z, -marker.dot(z));
  if (Math.abs(x.length() / radius - 1) > 0.18)
    throw Error("The wall pick must be on the circular outer wall.");
  x.normalize();
  return { center, radius, x, y: z.clone().cross(x), z };
}

export function bandFramePoint(frame: BandFrame, point: Vector3) {
  const d = point.clone().sub(frame.center);
  return new Vector3(d.dot(frame.x), d.dot(frame.y), d.dot(frame.z));
}
export function bandTemplate(radius: number, width: number, notch: number) {
  if (
    ![radius, width, notch].every(Number.isFinite) ||
    radius <= 0 ||
    width <= 0 ||
    notch < 0 ||
    notch > 120
  )
    throw Error("Invalid band dimensions.");
  // Tolerate rim picks between vertices and modestly tapered walls.
  const outer = radius * 1.2,
    inner = radius * 0.8;
  const reach = outer * 3,
    dy = reach * Math.tan((notch * Math.PI) / 360);
  const cutter = notch
    ? `translate([0,0,-1]) linear_extrude(height=${width + 2})
    polygon([[0,0],[${reach},${-dy}],[${reach},${dy}]]);`
    : "";
  return `$fn=96;
translate([0,0,${-width}]) difference() {
  cylinder(h=${width},r=${outer});
  translate([0,0,-1]) cylinder(h=${width + 2},r=${inner});
  ${cutter}
}`;
}
export type BandMesh = Pick<MeshData, "vertices" | "faces" | "segmentLabels">;
export function bandFaces(
  mesh: BandMesh,
  frame: BandFrame,
  stl: string,
  wallFace: number,
  hidden: Set<number>,
) {
  const solid = new STLLoader().parse(new TextEncoder().encode(stl).buffer);
  try {
    const tree = new MeshBVH(solid);
    solid.computeBoundingBox();
    const direction = new Vector3(0.96, 0.23, 0.11).normalize();
    const ray = new Ray(new Vector3(), direction);
    const a = new Vector3(),
      b = new Vector3(),
      c = new Vector3(),
      center = new Vector3(),
      radial = new Vector3();
    function read(index: number, v: Vector3) {
      const offset = mesh.faces[index] * 3;
      return v.fromArray(mesh.vertices, offset);
    }
    function wallFacing(i: number) {
      read(i * 3, a);
      read(i * 3 + 1, b);
      read(i * 3 + 2, c);
      center
        .copy(a)
        .add(b)
        .add(c)
        .multiplyScalar(1 / 3);
      radial.copy(center).sub(frame.center);
      radial.addScaledVector(frame.z, -radial.dot(frame.z)).normalize();
      return b.sub(a).cross(c.sub(a)).normalize().dot(radial);
    }
    const facing = wallFacing(wallFace);
    if (!Number.isFinite(facing) || facing < 0.5)
      throw Error("请点选杯沿下方的外壁 / Pick the outer wall below the lip.");
    const candidates = new Set<number>();
    const wallFaces: number[] = [];
    for (let i = 0; i < mesh.faces.length / 3; i++) {
      if (hidden.has(mesh.segmentLabels[i]) || wallFacing(i) < 0.5) continue;
      wallFaces.push(i);
      const local = bandFramePoint(frame, center);
      if (!solid.boundingBox!.containsPoint(local)) continue;
      ray.origin.copy(local);
      const hit = tree.raycastFirst(ray, DoubleSide);
      if (hit?.face && hit.face.normal.dot(direction) > 0) candidates.add(i);
    }
    const wall = connectedSurface(mesh, wallFaces, wallFace);
    // A circle through three picks always exists, even on a square cup.
    // Sample the cross-section two percent of the radius below the marked rim.
    // A few interrupted rays are allowed for the handle and minor rim details.
    const origin = frame.center
      .clone()
      .addScaledVector(frame.z, -0.02 * frame.radius);
    const probes = Array.from({ length: 32 }, (_, i) => {
      const angle = ((i + 0.5) * 2 * Math.PI) / 32;
      return new Ray(
        origin,
        frame.x
          .clone()
          .multiplyScalar(Math.cos(angle))
          .addScaledVector(frame.y, Math.sin(angle)),
      );
    });
    const supported = new Set<number>(),
      hitPoint = new Vector3();
    for (const face of wall) {
      read(3 * face, a);
      read(3 * face + 1, b);
      read(3 * face + 2, c);
      const heights = [a, b, c].map(
        (v) => v.dot(frame.z) - origin.dot(frame.z),
      );
      if (Math.min(...heights) > 0 || Math.max(...heights) < 0) continue;
      for (let i = 0; i < probes.length; i++) {
        if (supported.has(i)) continue;
        if (
          probes[i].intersectTriangle(a, b, c, false, hitPoint) &&
          Math.abs(hitPoint.distanceTo(origin) / frame.radius - 1) < 0.08
        )
          supported.add(i);
      }
    }
    if (supported.size < Math.ceil(probes.length * 0.8))
      throw Error(
        "杯口不符合圆形模板，请重新选择杯沿 / No consistent circular rim; reselect the rim.",
      );
    return wall.filter((face) => candidates.has(face));
  } finally {
    solid.dispose();
  }
}
