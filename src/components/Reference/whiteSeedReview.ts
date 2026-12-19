import { sharedEdges } from "./whiteTopology";
import type { SeedView } from "./whiteSeedVolume";
import { whiteSeedCut } from "./whiteSeedCut";

type Cores = { positive: number[]; negative: number[] };

// Count independent views for each connected island, not for the union of a
// whole semantic class. A lone wrong mark can otherwise punch a hole in a face.
export function unsupportedIslands(vertexCount: number, f: Uint32Array, parent: number[],
  selected: number[], observations: SeedView[], required?: Cores) {
  const side = new Int8Array(f.length / 3);
  for (const id of parent) side[id] = -1;
  for (const id of selected) side[id] = 1;
  const link = new Int32Array(side.length).fill(-1);
  function root(i: number) {
    while (link[i] >= 0) {
      if (link[link[i]] >= 0) link[i] = link[link[i]];
      i = link[i];
    }
    return i;
  }
  sharedEdges(vertexCount, side.length, e => f[e], (_, __, a, b) => {
    if (!side[a] || side[a] !== side[b]) return;
    let i = root(a), j = root(b);
    if (i === j) return;
    if (link[i] > link[j]) [i, j] = [j, i];
    link[i] += link[j];
    link[j] = i;
  });
  const votes = new Map<number, Set<string>>();
  for (const row of observations) {
    for (const key of ["positive", "negative"] as const) {
      for (const face of row[key]) {
        if (side[face] !== (key === "positive" ? 1 : -1)) return;
        const id = root(face);
        if (!votes.has(id)) votes.set(id, new Set());
        votes.get(id)!.add(row.view);
      }
    }
  }
  // Inferred terminals must lie on the correct side and be corroborated
  // by real views on the same island, including after a second cut.
  if (required) {
    for (const key of ["positive", "negative"] as const) {
      for (const face of required[key]) {
        if (side[face] !== (key === "positive" ? 1 : -1) || (votes.get(root(face))?.size ?? 0) < 2)
          return;
      }
    }
  }
  const unsupported = new Set<number>();
  const supported = new Set<number>();
  for (const [id, views] of votes) {
    if (views.size < 2) unsupported.add(id);
    else supported.add(side[id]);
  }
  if (supported.size !== 2) return;
  return new Set(unsupported.size ? parent.filter(id => unsupported.has(root(id))) : []);
}

export function reviewedSeedCut(v: Float32Array, f: Uint32Array, parent: number[],
  cores: Cores, observations: SeedView[]) {
  const original = whiteSeedCut(v, f, parent, cores.positive, cores.negative);
  if (!original.length) return [];
  const disputed = unsupportedIslands(v.length / 3, f, parent, original, observations);
  if (!disputed) return [];
  if (!disputed.size) return original;
  // Withdraw the disputed constraints and solve once more. Do not assign
  // the island directly to its neighbor or keep iterating until it passes.
  const keep = (face: number) => !disputed.has(face);
  const next = whiteSeedCut(v, f, parent, cores.positive.filter(keep), cores.negative.filter(keep));
  if (!next.length) return [];
  const retained = observations.map(row => ({
    view: row.view, positive: row.positive.filter(keep), negative: row.negative.filter(keep),
  }));
  return unsupportedIslands(v.length / 3, f, parent, next, retained)?.size === 0 ? next : [];
}
