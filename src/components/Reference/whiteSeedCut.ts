import { sharedEdges } from "./whiteTopology";

type Surface = {
  neighbors: Int32Array;
  reverse: Int32Array;
  distance: Float64Array;
  length: Float64Array;
  weight: Float64Array;
};

function surface(v: Float32Array, f: Uint32Array, faces: number[], local: Int32Array): Surface | undefined {
  const count = faces.length;
  const centers = new Float64Array(count * 3);
  const normals = new Float64Array(count * 3);
  for (let i = 0; i < count; i++) {
    const face = faces[i];
    if (!Number.isInteger(face) || face < 0 || face >= local.length || local[face] !== -1) return;
    local[face] = i;
    const a = 3 * f[3 * face], b = 3 * f[3 * face + 1], c = 3 * f[3 * face + 2];
    const x = v[b] - v[a], y = v[b + 1] - v[a + 1], z = v[b + 2] - v[a + 2];
    const u = v[c] - v[a], w = v[c + 1] - v[a + 1], t = v[c + 2] - v[a + 2];
    const nx = y * t - z * w, ny = z * u - x * t, nz = x * w - y * u;
    const size = Math.hypot(nx, ny, nz);
    if (!Number.isFinite(size)) return;
    for (let k = 0; k < 3; k++) centers[3 * i + k] = (v[a + k] + v[b + k] + v[c + k]) / 3;
    if (!size) continue; // A zero-area face supplies neither a seed nor a bridge.
    normals[3 * i] = nx / size;
    normals[3 * i + 1] = ny / size;
    normals[3 * i + 2] = nz / size;
  }

  const neighbors = new Int32Array(3 * count).fill(-1);
  const reverse = new Int32Array(neighbors.length);
  const distance = new Float64Array(neighbors.length);
  const length = new Float64Array(neighbors.length);
  const weight = new Float64Array(neighbors.length);
  const degree = new Uint8Array(count);
  // Use the full mesh incidence so a third face outside the current region
  // cannot turn a non-manifold edge into an apparent two-face connection.
  sharedEdges(v.length / 3, local.length, e => f[e], (i, j, left, right) => {
    const a = local[left], b = local[right];
    if (a < 0 || b < 0) return;
    // Two oppositely wound copies of a triangle share an edge and its
    // third vertex. They do not enclose a surface junction.
    if (f[3 * left] + f[3 * left + 1] + f[3 * left + 2] ===
        f[3 * right] + f[3 * right + 1] + f[3 * right + 2]) return;
    const ax = normals[3 * a], ay = normals[3 * a + 1], az = normals[3 * a + 2];
    const bx = normals[3 * b], by = normals[3 * b + 1], bz = normals[3 * b + 2];
    if (!(ax || ay || az) || !(bx || by || bz)) return;

    const dx = centers[3 * b] - centers[3 * a];
    const dy = centers[3 * b + 1] - centers[3 * a + 1];
    const dz = centers[3 * b + 2] - centers[3 * a + 2];
    const edgeLength = Math.hypot(v[3 * i] - v[3 * j], v[3 * i + 1] - v[3 * j + 1], v[3 * i + 2] - v[3 * j + 2]);
    // Use edge-midpoint distances so coincident centroids cannot collapse a path.
    const mx = (v[3 * i] + v[3 * j]) / 2 - centers[3 * a];
    const my = (v[3 * i + 1] + v[3 * j + 1]) / 2 - centers[3 * a + 1];
    const mz = (v[3 * i + 2] + v[3 * j + 2]) / 2 - centers[3 * a + 2];
    const step = Math.hypot(mx, my, mz) + Math.hypot(mx - dx, my - dy, mz - dz);
    const bend = Math.max(0, 1 - (ax * bx + ay * by + az * bz));
    // 1 - cos(angle), with half-strength discounts around 12° concave and
    // 27° convex. This favors valleys while preserving a cost on every edge.
    const concave = (ax - bx) * dx + (ay - by) * dy + (az - bz) * dz > 0;
    const crease = bend / (concave ? .022 : .11);
    const capacity = edgeLength * (.08 + .92 / (1 + crease));
    const ab = 3 * a + degree[a]++, ba = 3 * b + degree[b]++;
    neighbors[ab] = b;
    neighbors[ba] = a;
    reverse[ab] = ba;
    reverse[ba] = ab;
    distance[ab] = distance[ba] = step * (1 + bend);
    length[ab] = length[ba] = edgeLength;
    weight[ab] = weight[ba] = capacity;
  });
  return {neighbors, reverse, distance, length, weight};
}

function distances(graph: Surface, seeds: number[]) {
  const {neighbors, distance} = graph;
  const n = neighbors.length / 3;
  const d = new Float64Array(n).fill(Infinity);
  const heap = new Int32Array(n);
  const position = new Int32Array(n).fill(-1);
  let size = 0;

  function decrease(face: number, cost: number) {
    d[face] = cost;
    let gap = position[face];
    if (gap < 0) gap = size++;
    while (gap > 0) {
      const parent = (gap - 1) >> 1;
      if (d[heap[parent]] <= cost) break;
      position[heap[parent]] = gap;
      heap[gap] = heap[parent];
      gap = parent;
    }
    position[face] = gap;
    heap[gap] = face;
  }

  for (const seed of seeds) decrease(seed, 0);
  while (size) {
    const face = heap[0];
    const last = heap[--size];
    position[face] = -1;
    if (size) {
      let gap = 0;
      while (2 * gap + 1 < size) {
        let child = 2 * gap + 1;
        if (child + 1 < size && d[heap[child + 1]] < d[heap[child]]) child++;
        if (d[last] <= d[heap[child]]) break;
        position[heap[child]] = gap;
        heap[gap] = heap[child];
        gap = child;
      }
      heap[gap] = last;
      position[last] = gap;
    }
    for (let e = 3 * face; e < 3 * face + 3 && neighbors[e] >= 0; e++) {
      const next = neighbors[e];
      const cost = d[face] + distance[e];
      if (cost < d[next]) decrease(next, cost);
    }
  }
  return d;
}

function minimumCut(graph: Surface, ratio: Float64Array, margin: number) {
  const {neighbors, weight, reverse} = graph;
  const n = ratio.length, source = n, sink = n + 1;
  const head = new Int32Array(n + 2).fill(-1);
  const to = new Int32Array(neighbors.length);
  const next = new Int32Array(to.length);
  const residual = new Float64Array(to.length);
  const mapped = Int32Array.from(ratio, (r, i) => r < 0 ? -1 : r <= margin ? source : r >= 1 - margin ? sink : i);
  let edges = 0;
  for (let e = 0; e < neighbors.length; e++) {
    const b = neighbors[e];
    if (b < 0 || reverse[e] < e) continue;
    const u = mapped[Math.floor(e / 3)], v = mapped[b];
    if (u < 0 || v < 0 || u === v || u >= n && v >= n) continue;
    // The two arcs begin with the same capacity for an undirected link.
    to[edges] = v;
    next[edges] = head[u];
    residual[edges] = weight[e];
    head[u] = edges++;
    to[edges] = u;
    next[edges] = head[v];
    residual[edges] = weight[e];
    head[v] = edges++;
  }

  const levels = new Int32Array(head.length);
  const queue = new Int32Array(head.length);
  const cursor = new Int32Array(head.length);
  const path = new Int32Array(head.length);
  const bottleneck = new Float64Array(head.length);
  while (true) {
    levels.fill(-1);
    levels[source] = 0;
    queue[0] = source;
    let tail = 1;
    for (let i = 0; i < tail; i++) {
      const u = queue[i];
      if (levels[sink] >= 0 && levels[u] >= levels[sink]) break;
      for (let e = head[u]; e >= 0; e = next[e]) {
        const v = to[e];
        if (residual[e] > 0 && levels[v] < 0) {
          levels[v] = levels[u] + 1;
          queue[tail++] = v;
        }
      }
    }
    if (levels[sink] < 0) break;

    // Iterative blocking flow avoids overflowing the JS call stack on long seams.
    cursor.set(head);
    let depth = 0, u = source;
    bottleneck[0] = Infinity;
    while (true) {
      if (u === sink) {
        const flow = bottleneck[depth];
        let prefix = depth;
        for (let i = 0; i < depth; i++) {
          const edge = path[i];
          residual[edge] -= flow;
          residual[edge ^ 1] += flow;
          if (i < prefix) {
            bottleneck[i + 1] = Math.min(bottleneck[i], residual[edge]);
            if (residual[edge] <= 0) prefix = i;
          }
        }
        depth = prefix;
        u = to[path[prefix] ^ 1];
        continue;
      }
      let e = cursor[u];
      while (e >= 0 && (residual[e] <= 0 || levels[to[e]] !== levels[u] + 1)) e = next[e];
      cursor[u] = e;
      if (e >= 0) {
        path[depth] = e;
        bottleneck[depth + 1] = Math.min(bottleneck[depth], residual[e]);
        depth++;
        u = to[e];
      } else {
        levels[u] = -1;
        if (!depth) break;
        u = to[path[--depth] ^ 1];
      }
    }
  }

  return Uint8Array.from(mapped, i => i >= 0 && levels[i] >= 0 ? 1 : 0);
}

function supportedBoundary(graph: Surface, result: Uint8Array, ratio: Float64Array, margin: number) {
  const {neighbors, reverse, length, weight} = graph;
  let seam = 0, weighted = 0, positiveCore = 0, negativeCore = 0;
  for (let e = 0; e < neighbors.length; e++) {
    const b = neighbors[e], a = Math.floor(e / 3);
    if (b < 0 || reverse[e] < e || ratio[a] < 0 || ratio[b] < 0) continue;
    if (result[a] !== result[b]) {
      seam += length[e];
      weighted += weight[e];
    }
    if ((ratio[a] <= margin) !== (ratio[b] <= margin)) positiveCore += length[e];
    if ((ratio[a] >= 1 - margin) !== (ratio[b] >= 1 - margin)) negativeCore += length[e];
  }
  // Require either a sustained fold or a cut appreciably shorter than both
  // seed collars. Otherwise the minimum simply outlines the user's marks.
  return seam > 0 && (weighted <= .64 * seam || seam < .8 * Math.min(positiveCore, negativeCore));
}

/**
 * Split a region of the indexed mesh using face IDs from both sides.
 * Returns positive faces in the input region's order, or [] without a supported split.
 */
export function whiteSeedCut(
  v: Float32Array, f: Uint32Array, faces: number[], positive: number[], negative: number[],
): number[] {
  if (!v.length || v.length % 3 || f.length % 3 || faces.length < 2 || !positive.length || !negative.length) return [];
  const local = new Int32Array(f.length / 3).fill(-1);
  const graph = surface(v, f, faces, local);
  if (!graph) return [];
  const inRegion = (face: number) => Number.isInteger(face) && face >= 0 && face < local.length && local[face] >= 0;
  if (!positive.every(inRegion) || !negative.every(inRegion)) return [];
  const positives = Array.from(new Set(positive), face => local[face]);
  const negatives = Array.from(new Set(negative), face => local[face]);
  const positiveSet = new Set(positives);
  if (negatives.some(face => positiveSet.has(face))) return [];

  const fromPositive = distances(graph, positives);
  const fromNegative = distances(graph, negatives);
  // A disconnected shell with only one class of seeds supplies no evidence
  // for cutting that shell. Unseeded shells remain with the original region.
  if (positives.some(i => !Number.isFinite(fromNegative[i]))) return [];
  const ratio = fromPositive.map((d, i) => {
    const other = fromNegative[i];
    return Number.isFinite(d) && Number.isFinite(other) ? d / (d + other) : -1;
  });
  // Relative geodesic collars adapt to the separation of the marks and need
  // only two multi-source traversals, regardless of brush footprint size.
  const margin = .24;
  const result = minimumCut(graph, ratio, margin);

  // Contracting the seed collars can create source-side islands without an
  // actual marker. Keep only components connected to an explicit positive.
  const queue = positives.slice();
  const reached = new Uint8Array(faces.length);
  for (const i of queue) reached[i] = 1;
  for (let i = 0; i < queue.length; i++) {
    const face = queue[i];
    for (let e = 3 * face; e < 3 * face + 3 && graph.neighbors[e] >= 0; e++) {
      const other = graph.neighbors[e];
      if (result[other] && !reached[other]) {
        reached[other] = 1;
        queue.push(other);
      }
    }
  }
  if (!supportedBoundary(graph, reached, ratio, margin)) return [];
  return faces.filter((_, i) => reached[i]);
}
