import { measureWhiteSupportPairs } from "./whiteSupportSurface";
import { limbJointCollector } from "./whiteLimbJoint";
import { traceSkeleton, type Branch, type SkeletonPlan } from "./whiteSkeleton";
import type { MeshData } from "../../types/mesh";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";

export type TopologyJob = {
  mode: "white-topology";
  mesh: Pick<MeshData, "vertices" | "faces">;
  groups: Group[];
  skeleton?: SkeletonPlan;
};
export type Join = {
  a: string; b: string; edges: number; length: number; angle: number; sharp: number;
};
export type Topology = {
  bounds: Record<string,number[]>;
  joins: Join[];
  branches?: Branch[];
  supportPairs?: [string,string][];
};

// Bucket indexed edges by their smaller vertex. Keep all incidences so that
// open and non-manifold edges cannot be mistaken for a join between two parts.
export function sharedEdges(vertexCount:number, count:number, start:(e:number)=>number,
  visit:(i:number,j:number,a:number,b:number)=>void) {
  const heads = new Int32Array(vertexCount).fill(-1);
  const next = new Int32Array(3*count);
  const end = (e:number) => start(e%3===2 ? e-2 : e+1);
  for (let e=0;e<next.length;e++) {
    const i=Math.min(start(e),end(e));
    next[e]=heads[i];
    heads[i]=e;
  }
  const single = new Map<number,number>(), twin = new Map<number,number>();
  for (let i=0;i<heads.length;i++) {
    if (heads[i]<0) continue;
    single.clear(); twin.clear();
    for (let e=heads[i];e>=0;e=next[e]) {
      const j=Math.max(start(e),end(e));
      if (!single.has(j)) single.set(j,e);
      else twin.set(j,twin.has(j) ? -1 : e);
    }
    for (const [j,e] of twin) {
      const prev=single.get(j)!;
      if (e<0 || start(e)===start(prev)) continue;
      const a=Math.floor(e/3), b=Math.floor(prev/3);
      visit(i,j,a,b);
    }
  }
}

export function whiteTopology({mesh: {vertices:v,faces:f},groups,skeleton}: TopologyJob): Topology {
  const owners = new Int32Array(f.length/3).fill(-1);
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity,-Infinity,-Infinity];
  const boxes = groups.map((g,i) => {
    const box = [Infinity,Infinity,Infinity,-Infinity,-Infinity,-Infinity];
    for (const face of g.faceIndices) {
      owners[face] = i;
      for (let e=3*face;e<3*face+3;e++) {
        for (let k=0;k<3;k++) {
          const x = v[3*f[e]+k];
          if (x<box[k]) box[k]=x;
          if (x>box[k+3]) box[k+3]=x;
        }
      }
    }
    for (let k=0;k<3;k++) {
      lo[k] = Math.min(lo[k],box[k]);
      hi[k] = Math.max(hi[k],box[k+3]);
    }
    return box;
  });
  const scale = 100/Math.max(...hi.map((x,i)=>x-lo[i]),1e-9);
  const bounds: Topology["bounds"] = {};
  groups.forEach((g,i) => {
    bounds[g.id] = boxes[i].map((x,k)=>Math.round((x-lo[k%3])*scale));
  });
  function normal(face:number) {
    const i=3*f[3*face],j=3*f[3*face+1],k=3*f[3*face+2];
    const x=v[j]-v[i], y=v[j+1]-v[i+1], z=v[j+2]-v[i+2];
    const u=v[k]-v[i], w=v[k+1]-v[i+1], t=v[k+2]-v[i+2];
    return [y*t-z*w,z*u-x*t,x*w-y*u];
  }
  const mesh={vertices:v,faces:f};
  const branches=skeleton && traceSkeleton(mesh,groups,skeleton,scale);
  const limbs=branches?.length ? limbJointCollector(mesh,groups,owners,branches) : undefined;
  const pairs = new Map<number,Join>();
  sharedEdges(v.length/3,f.length/3,e=>f[e],(i,j,left,right)=>{
    const a=Math.min(owners[left],owners[right]), b=Math.max(owners[left],owners[right]);
    if (a===b || a<0) return;
    const key=a*groups.length+b;
    const u=normal(left), w=normal(right);
    const dot=(u[0]*w[0]+u[1]*w[1]+u[2]*w[2])/(Math.hypot(...u)*Math.hypot(...w));
    if (!Number.isFinite(dot)) return;
    const angle=Math.acos(Math.max(-1,Math.min(1,dot)))*180/Math.PI;
    const length=Math.hypot(v[3*i]-v[3*j],v[3*i+1]-v[3*j+1],v[3*i+2]-v[3*j+2]);
    limbs?.visit(i,j,left,right,length);
    const pair=pairs.get(key) ?? {a:groups[a].id,b:groups[b].id,edges:0,length:0,angle:0,sharp:0};
    pair.edges++;
    pair.angle+=angle*length;
    if (angle>45) pair.sharp+=length;
    pair.length+=length;
    pairs.set(key,pair);
  });
  for (const p of pairs.values()) {
    p.angle/=p.length;
    p.sharp/=p.length;
  }
  limbs?.finish();
  const joins=[...pairs.values()].sort((a,b)=>b.length-a.length);
  const supportPairs=measureWhiteSupportPairs(mesh,groups,joins);
  return {bounds,branches,joins,...(supportPairs.length ? {supportPairs} : {})};
}

export function graphHints(topology:Topology,numbers:Map<string,number>,visible:number[][]) {
  const shown = new Set(visible.flat());
  const boxes = [...numbers].filter(([,n])=>shown.has(n)).map(([key,n])=>[n,...topology.bounds[key]]);
  const links = topology.joins.flatMap(j=>{
    const a=numbers.get(j.a), b=numbers.get(j.b);
    return a && b && shown.has(a) && shown.has(b) && j.edges>=2
      ? [[a,b,Math.round(j.angle),Math.round(j.sharp*100)]] : [];
  });
  return {boxes,links:links.slice(0,144)};
}
