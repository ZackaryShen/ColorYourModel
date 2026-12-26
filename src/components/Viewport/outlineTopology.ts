type Geometry = { vertices: ArrayLike<number>; faces: ArrayLike<number> };

/** Importers can split vertices along normal or material seams. Weld exact
 * positions for outlines only, preserving all original face IDs and normals. */
function positionIds(vertices: ArrayLike<number>) {
  const count = vertices.length / 3;
  const ids = new Uint32Array(count);
  const table = new Int32Array(count * 2 + 1).fill(-1);
  const bits = new Int32Array(3);
  const xyz = new Float32Array(bits.buffer);
  for (let i = 0; i < count; i++) {
    const p = 3 * i;
    for (let j = 0; j < 3; j++) xyz[j] = vertices[p + j] || 0; // canonicalize -0
    const hash = Math.imul(bits[0], 73856093) ^ Math.imul(bits[1], 19349663) ^ Math.imul(bits[2], 83492791);
    let slot = (hash >>> 0) % table.length;
    while (table[slot] !== -1) {
      const q = 3 * table[slot];
      if (vertices[p] === vertices[q] && vertices[p + 1] === vertices[q + 1] && vertices[p + 2] === vertices[q + 2]) break;
      slot = (slot + 1) % table.length;
    }
    if (table[slot] === -1) table[slot] = i;
    ids[i] = table[slot];
  }
  return ids;
}

const next = (corner: number) => corner % 3 === 2 ? corner - 2 : corner + 1;

/** A corner represents the directed edge to its successor. Bucket chains
 * keep all incident faces, including non-manifold edges, without allocating
 * millions of tiny JS arrays. Bucket collisions are checked by both ends. */
export function outlineTopology({ vertices, faces }: Geometry) {
  const ids = positionIds(vertices);
  const head = new Int32Array(faces.length + 1).fill(-1);
  const link = new Int32Array(faces.length);
  const start = (corner: number) => ids[faces[corner]];
  const bucket = (a: number, b: number) =>
    ((Math.imul(Math.min(a, b), 73856093) ^ Math.imul(Math.max(a, b), 19349663)) >>> 0) % head.length;
  for (let i = 0; i < faces.length; i++) {
    const slot = bucket(start(i), start(next(i)));
    link[i] = head[slot];
    head[slot] = i;
  }
  return {
    boundary(selected: Iterable<number>, contains: (face: number) => boolean) {
      const points: number[] = [];
      for (const face of selected) {
        for (let i = 3 * face; i < 3 * face + 3; i++) {
          const a = start(i), b = start(next(i));
          let internal = false;
          for (let k = head[bucket(a, b)]; k !== -1; k = link[k]) {
            if (k === i) continue;
            const c = start(k), d = start(next(k));
            if ((c === a && d === b) || (c === b && d === a)) {
              internal = contains(Math.floor(k / 3));
              if (!internal) break;
            }
          }
          if (!internal) points.push(
            vertices[a * 3], vertices[a * 3 + 1], vertices[a * 3 + 2],
            vertices[b * 3], vertices[b * 3 + 1], vertices[b * 3 + 2],
          );
        }
      }
      return points;
    },
  };
}
