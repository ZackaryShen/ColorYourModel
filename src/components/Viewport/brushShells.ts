export type BrushShells = Uint8Array | Uint16Array | Uint32Array;

// Bucket each undirected edge by its smaller vertex. Within each bucket
// the larger vertex identifies all its faces, including non-manifold fans.
// A point contact alone is not an edge in the paint graph.
export function buildBrushShells(faces: Uint32Array, vertices: number): BrushShells {
  const offsets = new Uint32Array(vertices + 1);
  const upperCorners = new Uint32Array(faces.length);
  const count = faces.length / 3;
  const roots = new Int32Array(count).fill(-1);
  const next = (i: number) => (i % 3 === 2 ? i - 2 : i + 1);
  for (let i = 0; i < faces.length; i++) offsets[Math.min(faces[i], faces[next(i)])]++;
  for (let v = 1; v <= vertices; v++) offsets[v] += offsets[v - 1];
  for (let i = 0; i < faces.length; i++) {
    const j = next(i);
    const a = faces[i],
      b = faces[j];
    upperCorners[--offsets[Math.min(a, b)]] = a > b ? i : j;
  }

  function root(f: number) {
    while (roots[f] >= 0) {
      const parent = roots[f];
      if (roots[parent] >= 0) roots[f] = roots[parent];
      f = parent;
    }
    return f;
  }

  const match = new Uint32Array(vertices);
  let components = count;
  for (let v = 0; v < vertices; v++) {
    const end = offsets[v + 1];
    for (let i = offsets[v]; i < end; i++) {
      const k = upperCorners[i],
        high = faces[k],
        f = Math.floor(k / 3);
      if (!match[high]) {
        match[high] = f + 1;
        continue;
      }
      let a = root(f),
        b = root(match[high] - 1);
      if (a === b) continue;
      if (roots[a] > roots[b]) {
        const temp = a;
        a = b;
        b = temp;
      }
      roots[a] += roots[b];
      roots[b] = a;
      components--;
    }
    for (let i = offsets[v]; i < end; i++) match[faces[upperCorners[i]]] = 0;
  }

  // A single shell needs no lookup on the main thread.
  if (components <= 1) return new Uint8Array(0);
  const Type = components <= 256 ? Uint8Array : components <= 65536 ? Uint16Array : Uint32Array;
  const shells = new Type(count);
  let id = 0;
  for (let i = 0; i < count; i++) if (roots[i] < 0) shells[i] = id++;
  for (let i = 0; i < count; i++) shells[i] = shells[root(i)];
  return shells;
}
