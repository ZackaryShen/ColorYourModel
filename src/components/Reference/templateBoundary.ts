import { Vector3 } from "three";

type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };

// Build edge incidence once for all angle tests in the same search band.
export function creaseNeighbors(mesh: Mesh, band: number[]) {
  const { vertices, faces } = mesh;
  const n = vertices.length / 3;
  const edges = new Map<number, number[]>();
  const normals = new Map<number, Vector3>();
  const vertex = (i: number) => new Vector3().fromArray(vertices, faces[i] * 3);
  const key = (f: number, k: number) => {
    const a = faces[3*f+k], b = faces[3*f+(k+1)%3];
    return Math.min(a,b) * n + Math.max(a,b);
  };
  for (const f of band) {
    for (let k = 0; k < 3; k++) edges.set(key(f, k), []);
  }
  // Count all incident faces, including occluders outside the allowed band.
  for (let f = 0; f < faces.length / 3; f++) {
    for (let k = 0; k < 3; k++) edges.get(key(f, k))?.push(f);
  }
  function normal(f: number) {
    let value = normals.get(f);
    if (!value) {
      const a = vertex(3*f);
      value = vertex(3*f+1).sub(a).cross(vertex(3*f+2).sub(a)).normalize();
      normals.set(f, value);
    }
    return value;
  }
  return (f: number, cosine: number, visit: (next: number, edge: number, dot: number) => void) => {
    for (let k = 0; k < 3; k++) {
      const pair = edges.get(key(f, k));
      if (pair?.length !== 2) continue;
      const next = pair[0] === f ? pair[1] : pair[0];
      const dot = normal(f).dot(normal(next));
      if (dot > cosine) visit(next, k, dot);
    }
  };
}

// Grow only inside a template's uncertainty band. Require a manifold edge
// and a normal closer to a continuation than to a perpendicular wall.
export function growTemplate(mesh: Mesh, seeds: number[], band: number[]) {
  const neighbors = creaseNeighbors(mesh, band);
  const allowed = new Set(band), reached = new Set<number>();
  const queue = [...seeds];
  for (let i = 0; i < queue.length; i++) {
    neighbors(queue[i], Math.SQRT1_2, next => {
      if (allowed.has(next) && !reached.has(next)) {
        reached.add(next);
        queue.push(next);
      }
    });
  }
  return reached;
}
