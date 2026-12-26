import { outlineTopology } from "./outlineTopology";

export type OutlineMesh = {
  vertices: Float32Array;
  faces: Uint32Array;
  segmentLabels: Uint32Array;
};
export type Query = { hidden: number[] } & ({ labels: number[] } | { selected: Uint32Array });

export function outlineQueries(mesh: OutlineMesh) {
  const topology = outlineTopology(mesh);
  const labels = mesh.segmentLabels;
  // Linked face lists cost four bytes per face regardless of partition size.
  const first = new Map<number, number>();
  const next = new Int32Array(labels.length);
  for (let i = labels.length - 1; i >= 0; i--) {
    next[i] = first.get(labels[i]) ?? -1;
    first.set(labels[i], i);
  }
  function* members(label: number) {
    for (let i = first.get(label) ?? -1; i >= 0; i = next[i]) yield i;
  }
  return (query: Query) => {
    const hidden = new Set(query.hidden);
    if ("selected" in query) {
      const selected = new Set<number>();
      for (const face of query.selected) if (!hidden.has(labels[face])) selected.add(face);
      return [new Float32Array(topology.boundary(selected, face => selected.has(face)))];
    }
    const points: number[][] = [[], []];
    for (const [i, label] of query.labels.entries()) {
      if (hidden.has(label)) continue;
      const vertices = topology.boundary(members(label), face => labels[face] === label);
      for (const coordinate of vertices) points[i === 0 ? 0 : 1].push(coordinate);
    }
    return points.map(coords => new Float32Array(coords));
  };
}
