import { DoubleSide, Ray, Vector3 } from "three";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import { MeshBVH } from "three-mesh-bvh";
import { sharedEdges } from "./whiteTopology";

export type SeedView = {
  view: string;
  positive: number[];
  negative: number[];
};
type Render = (source: string) => Promise<string>;

// Reconstruct two disjoint cores. Leave at least a third of the separation
// unclaimed so that the mesh, rather than a sphere, determines the seam.
export async function seedVolumes(v: Float32Array, f: Uint32Array, parent: number[],
  views: SeedView[], render: Render) {
  if (v.length % 3 || f.length % 3 || f.some(i => i >= v.length / 3)) return;
  const observations = views.filter(row => row.positive.length || row.negative.length);
  for (const key of ["positive", "negative"] as const) {
    if (new Set(observations.filter(row => row[key].length).map(row => row.view)).size < 2) return;
  }
  const include = [...new Set(observations.flatMap(row => row.positive))];
  const exclude = [...new Set(observations.flatMap(row => row.negative))];
  const index = new Map(parent.map((id, i) => [id, i]));
  if (include.length + exclude.length > 64 || include.some(id => exclude.includes(id)) ||
      ![...include, ...exclude].every(id => index.has(id)) || index.size !== parent.length) return;

  const xyz = new Float64Array(3 * parent.length);
  const low = new Vector3(Infinity, Infinity, Infinity);
  const high = low.clone().negate();
  const p = new Vector3(), temp = new Vector3();
  for (const [i, face] of parent.entries()) {
    if (!Number.isInteger(face) || face < 0 || 3 * face + 2 >= f.length) return;
    p.setScalar(0);
    for (let k = 0; k < 3; k++) p.add(temp.fromArray(v, 3 * f[3 * face + k]));
    p.multiplyScalar(1 / 3).toArray(xyz, i * 3);
    low.min(p);
    high.max(p);
  }
  const scale = high.distanceTo(low);
  if (!(scale > 0 && Number.isFinite(scale))) return;
  const center = (id: number) => new Vector3().fromArray(xyz, 3 * index.get(id)!).sub(low).divideScalar(scale);
  const adj = new Int32Array(3 * parent.length).fill(-1);
  const degree = new Uint8Array(parent.length);
  sharedEdges(v.length / 3, f.length / 3, e => f[e], (_, __, left, right) => {
    const a = index.get(left), b = index.get(right);
    if (a === undefined || b === undefined) return;
    adj[3 * a + degree[a]++] = b;
    adj[3 * b + degree[b]++] = a;
  });

  async function core(seeds: number[], others: number[]) {
    const opposite = others.map(center);
    const balls = seeds.map(center).map(point => {
      // Cap a sparse pick at 1/20 of the patch diagonal to keep it local.
      const radius = Math.min(.05, ...opposite.map(q => point.distanceTo(q) / 3));
      return radius > 1e-6 ? `translate([${point.toArray()}]) sphere(r=${radius},$fn=12);` : "";
    });
    if (balls.includes("")) return;
    const stl = await render(`union(){${balls.join("\n")}}`);
    const solid = new STLLoader().parse(new TextEncoder().encode(stl).buffer);
    try {
      if (solid.getAttribute("position").count < 12) return;
      const tree = new MeshBVH(solid);
      const ray = new Ray(new Vector3(), new Vector3(.93, .33, .15).normalize());
      const checked = new Uint8Array(parent.length);
      const queue: number[] = [];
      function enqueue(i: number) {
        if (i < 0 || checked[i]) return;
        checked[i] = 1;
        ray.origin.fromArray(xyz, i * 3).sub(low).divideScalar(scale);
        const hit = tree.raycastFirst(ray, DoubleSide);
        if (hit?.face && hit.face.normal.dot(ray.direction) > 0) queue.push(i);
      }
      for (const id of seeds) enqueue(index.get(id)!);
      if (queue.length !== seeds.length) return;
      // Never expand through air to a nearby disconnected surface.
      for (let j = 0; j < queue.length; j++) {
        for (let k = 0; k < 3; k++) enqueue(adj[3 * queue[j] + k]);
      }
      return queue.map(i => parent[i]);
    } finally {
      solid.dispose();
    }
  }
  const positive = await core(include, exclude);
  if (!positive) return;
  const negative = await core(exclude, include);
  if (!negative) return;
  const mask = new Set(positive);
  if (negative.some(id => mask.has(id))) return;
  return { positive, negative };
}
