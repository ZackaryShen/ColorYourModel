export interface LassoIndex {
  offsets: Uint32Array;
  incident: Uint32Array;
  normals: Float32Array;
}

export function adjacentFaces(index: LassoIndex, vertex: number) {
  return index.incident.subarray(index.offsets[vertex], index.offsets[vertex + 1]);
}

/** Compressed incidence, with unit face normals so large faces do not bias snapping. */
export function buildLassoIndex(vertices: ArrayLike<number>, faces: ArrayLike<number>): LassoIndex {
  const offsets = new Uint32Array(vertices.length / 3 + 1);
  const incident = new Uint32Array(faces.length);
  const normals = new Float32Array(vertices.length);
  for (let i = 0; i < faces.length; i += 3) {
    const a = faces[i] * 3,
      b = faces[i + 1] * 3,
      c = faces[i + 2] * 3;
    const u = vertices[b] - vertices[a],
      v = vertices[b + 1] - vertices[a + 1],
      w = vertices[b + 2] - vertices[a + 2];
    const x = vertices[c] - vertices[a],
      y = vertices[c + 1] - vertices[a + 1],
      z = vertices[c + 2] - vertices[a + 2];
    const nx = v * z - w * y,
      ny = w * x - u * z,
      nz = u * y - v * x;
    const length = Math.sqrt(nx * nx + ny * ny + nz * nz) || 1;
    for (let j = i; j < i + 3; j++) {
      const vertex = faces[j];
      offsets[vertex]++;
      normals[vertex * 3] += nx / length;
      normals[vertex * 3 + 1] += ny / length;
      normals[vertex * 3 + 2] += nz / length;
    }
  }
  let sum = 0;
  for (let i = 0; i < offsets.length; i++) {
    sum += offsets[i];
    offsets[i] = sum;
  }
  // Walk backwards. Each running end offset becomes its final start offset.
  for (let i = faces.length - 1; i >= 0; i--) incident[--offsets[faces[i]]] = Math.floor(i / 3);
  for (let i = 0; i < normals.length; i += 3) {
    const x = normals[i],
      y = normals[i + 1],
      z = normals[i + 2];
    const length = Math.sqrt(x * x + y * y + z * z) || 1;
    normals[i] /= length;
    normals[i + 1] /= length;
    normals[i + 2] /= length;
  }
  return { offsets, incident, normals };
}
