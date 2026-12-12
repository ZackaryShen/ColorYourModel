import { Vector3 } from "three";
import type { MeshData } from "../../types/mesh";
import type { GeometryClass } from "./geometryClasses";

// Only a shallow, extended join can be auto-approved. Use the 15° planar
// tolerance of CYM fusion and require at least two distinct shared edges.
export function shallowSeam(mesh: Pick<MeshData, "vertices" | "faces">, a: GeometryClass, b: GeometryClass) {
  const { vertices, faces } = mesh;
  const n = vertices.length / 3;
  const boundary = new Map<number, number>();
  const vertex = (i: number) => new Vector3().fromArray(vertices, i*3);
  function normal(f: number) {
    const p = vertex(faces[f*3]);
    return vertex(faces[f*3+1]).sub(p).cross(vertex(faces[f*3+2]).sub(p)).normalize();
  }
  const minDot = Math.cos(Math.PI / 12);
  let shared = 0;
  for (const region of [a,b]) {
    for (const f of region.members[0].faceIndices) {
      for (let j = 0; j < 3; j++) {
        const x = faces[3*f+j], y = faces[3*f+(j+1)%3];
        const key = Math.min(x,y)*n + Math.max(x,y);
        const other = boundary.get(key);
        if (region === a) {
          if (other === undefined) boundary.set(key, f);
          else boundary.set(key, -1);
        } else if (other !== undefined) {
          if (other < 0 || !(normal(f).dot(normal(other)) >= minDot)) return false;
          boundary.set(key, -1);
          shared++;
        }
      }
    }
  }
  return shared >= 2;
}
