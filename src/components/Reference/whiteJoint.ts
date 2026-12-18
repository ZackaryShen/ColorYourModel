import { sharedEdges } from "./whiteTopology";
import { supportSections } from "./whiteContacts";
import { Vector3 } from "three";
import type { MeshData } from "../../types/mesh";

type Mesh = Pick<MeshData,"vertices"|"faces">;
export type Joint = { proximal?:string; center: number[]; axis: number[]; support?: ReturnType<typeof supportSections> };

// A plane can cross several branches of a folded surface. Keep one connected
// region per side and one physical interface. Point contacts cannot join faces.
export function connectedJoint({vertices:v,faces:f}: Mesh, sides: number[][]) {
  const ids = sides.flat();
  const n = ids.length;
  const side = (i:number) => i < sides[0].length ? 0 : 1;
  const parent = Int32Array.from(ids,(_,i)=>i);
  function root(i:number) {
    while (parent[i]!==i) {
      parent[i]=parent[parent[i]];
      i=parent[i];
    }
    return i;
  }
  const start = (e:number) => f[3*ids[Math.floor(e/3)]+e%3];
  const crossings: number[][] = [];
  sharedEdges(v.length/3,n,start,(i,j,a,b)=>{
    if (side(a)===side(b)) parent[root(a)]=root(b);
    else crossings.push([i,j,a,b]);
  });

  const area = new Float64Array(n);
  const point = (id:number) => new Vector3().fromArray(v,3*id);
  const largest = [-1,-1];
  for (let i=0;i<n;i++) {
    const a=point(start(3*i)), b=point(start(3*i+1)), c=point(start(3*i+2));
    const r=root(i), s=side(i);
    area[r]+=b.sub(a).cross(c.sub(a)).length();
    if (largest[s]<0 || area[r]>area[largest[s]]) largest[s]=r;
  }
  if (largest.some(r=>r<0 || !(area[r]>0))) return;
  const borders = new Set<number>();
  const ring = new Map<number,number[]>();
  function link(i:number,j:number) {
    if (!ring.has(i)) ring.set(i,[]);
    ring.get(i)!.push(j);
  }
  const center = new Vector3();
  let length=0;
  for (const [i,j,a,b] of crossings) {
    const ra=root(a), rb=root(b);
    if (!largest.includes(ra) && !largest.includes(rb)) return;
    if (largest.includes(ra)) borders.add(rb);
    if (largest.includes(rb)) borders.add(ra);
    if (!largest.includes(ra) || !largest.includes(rb)) continue;
    link(i,j); link(j,i);
    const u=point(i), w=point(j), d=u.distanceTo(w);
    center.addScaledVector(u.add(w),d/2);
    length+=d;
  }
  if (!(length>0) || ring.size<3) return;
  const seen=new Set<number>(), stack=[ring.keys().next().value!];
  while (stack.length) {
    const i=stack.pop()!;
    if (seen.has(i)) continue;
    seen.add(i);
    const neighbors=ring.get(i)!;
    if (neighbors.length>2) return;
    stack.push(...neighbors);
  }
  if (seen.size!==ring.size) return;

  // Only repair minor islands directly attached to the opposite main patch.
  // Use a surface-area budget (5% per side), independent of tessellation.
  const regions: number[][] = [[],[]];
  const spill = [0,0];
  const centers = [new Vector3(), new Vector3()];
  for (let i=0;i<n;i++) {
    const r=root(i), s=side(i);
    if (r===largest[s]) {
      regions[s].push(ids[i]);
      const a=point(start(3*i)), b=point(start(3*i+1)), c=point(start(3*i+2));
      const weight=b.clone().sub(a).cross(c.clone().sub(a)).length();
      centers[s].addScaledVector(a.add(b).add(c),weight/(3*area[r]));
    } else {
      if (!borders.has(r)) return;
      if (i===r) spill[s]+=area[r];
      regions[1-s].push(ids[i]);
    }
  }
  if (spill.some((x,s)=>x>area[largest[s]]*.05)) return;
  const axis=centers[1].sub(centers[0]).normalize();
  if (!(axis.lengthSq()>0)) return;
  const support=supportSections({vertices:v,faces:f},regions,axis.toArray());
  return {regions,joint:{center:center.divideScalar(length).toArray(),axis:axis.toArray(),support}};
}
