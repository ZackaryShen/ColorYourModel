import { Box3, Triangle, Vector3 } from "three";
import type { GeometryClass } from "./geometryClasses";

type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };
type Anchor = { id: string; faceIndices: number[]; fitted?: boolean };

// A passenger pad can also sit behind the saddle. Require a shell that
// returns under the tail and extends above and beyond the silencer.
export function correctTail(
  mesh: Mesh,
  wheels: { tread: number[] }[],
  groups: Anchor[],
  group: GeometryClass,
  zh: boolean,
): GeometryClass {
  if (
    wheels.length !== 2 ||
    group.originalName ||
    group.members.length !== 1 ||
    (group.other && group.other.name !== group.name) ||
    !/^(?:后座垫|后坐垫|后座|后排座椅|后座椅|座垫|坐垫|(?:rear|passenger|pillion) (?:seat|pad|saddle)|pillion)$/i.test(
      group.name,
    )
  )
    return group;
  const fitted = (key: string) => groups.filter((g) => g.fitted && g.id.startsWith("body:" + key + ":"));
  const seat = fitted("saddle"),
    pipes = fitted("silencer");
  if (seat.length !== 2 || pipes.length !== 2) return group;
  const point = new Vector3();
  function center(faces: number[]) {
    const box = new Box3();
    for (const f of faces)
      for (let k = 0; k < 3; k++)
        box.expandByPoint(point.fromArray(mesh.vertices, 3 * mesh.faces[3 * f + k]));
    return box.getCenter(new Vector3());
  }
  const saddle = seat.flatMap((s) => s.faceIndices),
    exhaust = pipes.flatMap((p) => p.faceIndices);
  const outlet = center(exhaust);
  const [rear, front] = wheels
    .map((w) => center(w.tread))
    .sort((a, b) => a.distanceToSquared(outlet) - b.distanceToSquared(outlet));
  const base = rear.distanceTo(front);
  const along = rear.clone().sub(front).normalize();
  const up = center(saddle).sub(rear);
  up.addScaledVector(along, -up.dot(along)).normalize();
  if (!base || !up.lengthSq() || outlet.clone().sub(front).dot(along) < 0.75 * base) return group;

  const triangle = new Triangle();
  function profile(faces: number[]) {
    let start = Infinity,
      end = -Infinity,
      low = Infinity,
      high = -Infinity,
      top = 0,
      back = 0,
      underside = 0,
      area = 0;
    for (const f of faces) {
      triangle.a.fromArray(mesh.vertices, 3 * mesh.faces[3 * f]);
      triangle.b.fromArray(mesh.vertices, 3 * mesh.faces[3 * f + 1]);
      triangle.c.fromArray(mesh.vertices, 3 * mesh.faces[3 * f + 2]);
      for (const v of [triangle.a, triangle.b, triangle.c]) {
        point.copy(v).sub(rear);
        const x = point.dot(along) / base,
          z = point.dot(up) / base;
        start = Math.min(start, x);
        end = Math.max(end, x);
        low = Math.min(low, z);
        high = Math.max(high, z);
      }
      const weight = triangle.getArea();
      area += weight;
      const normal = triangle.getNormal(point);
      if (normal.dot(up) > 0.6) top += weight;
      if (normal.dot(up) < -0.6) underside += weight;
      if (normal.dot(along) > 0.6) back += weight;
    }
    return { start, end, low, high, top: top / area, underside: underside / area, back: back / area };
  }
  const shell = profile(group.members[0].faceIndices),
    pad = profile(saddle),
    pipe = profile(exhaust);
  // Wheelbase-relative clearance tolerates small seam triangles. Require
  // substantial rear and underside area, not just a thin bevel on a seat.
  if (
    shell.start < pad.end - 0.025 ||
    shell.start > 0 ||
    shell.low < pipe.high - 0.025 ||
    shell.end < Math.max(0.1, pipe.end) ||
    shell.high - shell.low < 0.08 ||
    !(shell.top > 0.15 && shell.top < 0.55 && shell.back > 0.1 && shell.underside > 0.1)
  )
    return group;
  return { ...group, name: zh ? "尾壳" : "Tail cowl", originalName: group.name, other: undefined };
}
