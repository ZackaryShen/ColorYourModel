import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import type { MeshData } from "../../types/mesh";
import type { WhiteCut } from "./whiteSplit";
import { qualifiedLimb } from "./whiteVocabulary";
import type { LimbJoint } from "./whiteLimbJoint";

type Mesh = Pick<MeshData,"vertices"|"faces">;
export type SkeletonPlan = {
  upper?: string; lower?: string; tips: string[]; exclude: string[]; uncertain?: string[];
  weakRoots?: string[]; trunkCandidates?: string[];
  captureAnchors?: boolean;
};
export type Branch = {
  target:string;
  upper?:Route;
  lower?:Route;
  joint?:LimbJoint;
};
type Route = {
  root:string; distance:number; via:string[]; uncertain?:true;
  samples?: { point:[number,number,number]; region:string }[];
};
const anchorPatterns={
  upper:[/^(胸部?|胸甲|胸膛|胸肩躯干|上身|上半身|chest|breastplate|upper torso)$/,
    /^(颈部?|脖子|头部?|neck|head)$/, /^(脸部?|面部|face)$/, /^(马甲|背心|vest|waistcoat)$/],
  lower:[/^(骨盆|髋部?|腰部?|腰胯部?|pelvis|hips?|waist)$/, /^(臀部?|buttocks)$/, /^(腰带|belt)$/],
};
const normalize=(name:string)=>name.normalize("NFKC").trim().toLowerCase();
export function skeletonAnchor(name:string) {
  const label=normalize(name);
  return (["upper","lower"] as const).find(side=>anchorPatterns[side].some(pattern=>pattern.test(label)));
}

export function skeletonLimb(name:string) {
  return Boolean(qualifiedLimb(name));
}

export function skeletonUncertain(name:string) {
  return /特效|树干|云团|火焰|鬼火|支撑|尖刺|烟雾|\b(effects?|flames?|smoke|props?|tree|trunk|supports?|spikes?)\b/.test(normalize(name));
}

// The first pass supplies hypotheses only. In particular a "shoe" and a
// "hand" are identical requests for an independent trace to the same roots.
export function skeletonPlan(names:Map<string,string>,cuts:WhiteCut[]):SkeletonPlan | undefined {
  const split = new Map(cuts.map(c=>[c.parent,c]));
  const labels = [...names].map(([id,s])=>[id,normalize(s)]);
  const root = (...terms:RegExp[]) => {
    for (const pattern of terms) {
      const hits=labels.filter(([id,s])=>!split.has(id) && pattern.test(s));
      if (hits.length) return hits.length===1 ? hits[0][0] : undefined;
    }
  };
  const upper=root(...anchorPatterns.upper), lower=root(...anchorPatterns.lower);
  const exclude=labels.filter(([,s])=>/^(底座|地台|平台|base|pedestal|platform)$/.test(s)).map(([id])=>id);
  const limbs=labels.filter(([,s])=>skeletonLimb(s) && !skeletonUncertain(s));
  if ((!upper && !lower) || limbs.length<2) return;
  const tips=limbs.flatMap(([id])=>split.get(id)?.children.map(g=>g.id) ?? [id]);
  // Props can carry the surface path in a fused print. Keep those paths as
  // hypotheses but do not infer limb ownership from a route along a prop.
  const uncertain=labels.filter(([,s])=>skeletonUncertain(s))
    .flatMap(([id])=>split.get(id)?.children.map(g=>g.id) ?? [id]);
  return {upper,lower,tips,exclude,...(uncertain.length ? {uncertain} : {})};
}

// Represent each surface by its indexed vertex nearest the area centroid.
// The centroid itself may be inside a cavity or even on another limb.
function landmark({vertices:v,faces:f}:Mesh, group:Group) {
  let x=0,y=0,z=0,total=0;
  for (const face of group.faceIndices) {
    const a=3*f[3*face], b=3*f[3*face+1], c=3*f[3*face+2];
    const u=v[b]-v[a],w=v[b+1]-v[a+1],t=v[b+2]-v[a+2];
    const p=v[c]-v[a],q=v[c+1]-v[a+1],r=v[c+2]-v[a+2];
    const area=Math.hypot(w*r-t*q,t*p-u*r,u*q-w*p);
    x+=area*(v[a]+v[b]+v[c]);
    y+=area*(v[a+1]+v[b+1]+v[c+1]);
    z+=area*(v[a+2]+v[b+2]+v[c+2]);
    total+=3*area;
  }
  if (!(total>0)) return -1;
  x/=total; y/=total; z/=total;
  let best=Infinity, index=-1;
  for (const face of group.faceIndices) for (let e=face*3;e<face*3+3;e++) {
    const i=3*f[e];
    const d=(v[i]-x)**2+(v[i+1]-y)**2+(v[i+2]-z)**2;
    if (d<best) { best=d; index=f[e]; }
  }
  return index;
}

// Indexed vertex walks recover context across fragmented triangle seams.
// Never weld nearby vertices or reuse these paths as CYM merge permission.
export function traceSkeleton(mesh:Mesh, groups:Group[], plan:SkeletonPlan, scale:number) {
  const {vertices:v,faces:f}=mesh, n=v.length/3;
  const tips=new Set(plan.tips), uncertain=new Set(plan.uncertain);
  const pathRegions=new Set([...tips,...(plan.trunkCandidates ?? [])]);
  const assembly=(id:string)=>id.split(":").slice(0,3).join(":");
  const ranges=new Map<string,number>();
  const part=new Int32Array(n);
  const marks=new Map<string,number>();
  const owner=new Int32Array(f.length/3).fill(-1);
  const blocked=new Uint8Array(n);
  groups.forEach((g,i)=>{
    if (tips.has(g.id) || g.id===plan.upper || g.id===plan.lower) {
      const mark=landmark(mesh,g);
      if (mark>=0) marks.set(g.id,mark);
    }
    const range=assembly(g.id);
    if (!ranges.has(range)) ranges.set(range,ranges.size+1);
    const component=ranges.get(range)!;
    const exclude=plan.exclude.includes(g.id);
    for (const face of g.faceIndices) {
      owner[face]=i;
      for (let j=0;j<3;j++) {
        const i=f[3*face+j];
        if (exclude || part[i] && part[i]!==component) blocked[i]=1;
        part[i]=component;
      }
    }
  });
  const head=new Int32Array(n).fill(-1),next=new Int32Array(f.length);
  for (let e=0;e<f.length;e++) {
    const i=f[e];
    if (blocked[i] || owner[Math.floor(e/3)]<0) continue;
    next[e]=head[i]; head[i]=e;
  }
  const branches=plan.tips.filter(id=>marks.has(id)).map((target):Branch=>({target}));
  const dist=new Float64Array(n), previous=new Int32Array(n), region=new Int32Array(n);
  const heap=new Int32Array(n), slot=new Int32Array(n);
  function put(k:number,i:number) { heap[k]=i; slot[i]=k; }
  // A single shared vertex is insufficient. Look for a second way around
  // the interior of the shortest path, staying in this assembly.
  const visited=new Uint8Array(n);
  function bypass(path:number[], start:number, root:number) {
    visited.fill(0);
    for (const i of path) visited[i]=1;
    let count=1;
    heap[0]=start;
    for (let k=0;k<count;k++) {
      const i=heap[k];
      for (let e=head[i];e>=0;e=next[e]) {
        const a=e-e%3;
        for (let j=a;j<a+3;j++) {
          const b=f[j];
          if (b===root && i!==start) return true;
          if (!visited[b] && !blocked[b]) { visited[b]=1; heap[count++]=b; }
        }
      }
    }
    return false;
  }
  for (const side of ["upper","lower"] as const) {
    const id=plan[side];
    if (!id) continue;
    const root=marks.get(id);
    if (root===undefined || blocked[root]) continue;
    dist.fill(Infinity); slot.fill(-1); dist[root]=0;
    let size=1;
    put(0,root);
    while (size) {
      const i=heap[0], last=heap[--size];
      let k=0;
      while (2*k+1<size) {
        let child=k*2+1;
        if (child+1<size && dist[heap[child+1]]<dist[heap[child]]) child++;
        if (dist[heap[child]]>=dist[last]) break;
        put(k,heap[child]); k=child;
      }
      if (size) put(k,last);
      for (let e=head[i];e>=0;e=next[e]) {
        const a=e-e%3;
        for (let j=a;j<a+3;j++) {
          const b=f[j];
          if (blocked[b] || dist[b]<=dist[i]) continue;
          const d=dist[i]+Math.sqrt((v[3*i]-v[3*b])**2+(v[3*i+1]-v[3*b+1])**2+(v[3*i+2]-v[3*b+2])**2);
          if (!(d<dist[b])) continue;
          dist[b]=d; previous[b]=i; region[b]=owner[a/3];
          let p=slot[b]<0 ? size++ : slot[b];
          while (p && dist[heap[(p-1)>>1]]>d) {
            put(p,heap[(p-1)>>1]); p=(p-1)>>1;
          }
          put(p,b);
        }
      }
    }
    for (const branch of branches) {
      const target=branch.target;
      if (assembly(target)!==assembly(id)) continue;
      const tip=marks.get(target)!;
      if (!Number.isFinite(dist[tip]) || tip===root) continue;
      const path=[tip], lengths=new Map<string,number>();
      let propLength=0;
      for (let i:number=tip;i!==root;i=previous[i]) {
        path.push(previous[i]);
        const g=groups[region[i]]?.id;
        const length=(dist[i]-dist[previous[i]])*scale;
        if (uncertain.has(g)) propLength+=length;
        if (g && g!==id && g!==target && pathRegions.has(g)) lengths.set(g,(lengths.get(g) ?? 0)+length);
      }
      if (!bypass(path,tip,root)) continue;
      // Ignore incidental grazes shorter than two normalized box units.
      const via=[...lengths].filter(([,length])=>length>=2).map(([key])=>key);
      const samples = plan.captureAnchors ? path.flatMap((i, j) => {
        const g = j === path.length-1 ? id : groups[region[i]]?.id;
        return g ? [{ point: [v[3*i],v[3*i+1],v[3*i+2]] as [number,number,number], region:g }] : [];
      }) : undefined;
      branch[side]={root:id,distance:Math.round(dist[tip]*scale),via,...(propLength>=2 ? {uncertain:true} : {}),
        ...(samples ? {samples} : {})};
    }
  }
  return branches.filter(b=>b.upper || b.lower);
}

// Distances are context, never merge links. Zero denotes unavailable evidence.
export function skeletonHints(branches:Branch[], numbers:Map<string,number>, visible:number[][]) {
  const shown=new Set(visible.flat());
  const visibleId=(key:string)=>{
    const id=numbers.get(key);
    return id && shown.has(id) ? id : 0;
  };
  return branches.flatMap(({target,upper,lower})=>{
    const id=visibleId(target);
    if (!id) return [];
    const via=(r:Route)=>r.via.length ? visibleId(r.via[0]) : 0;
    if (!upper?.distance || !lower?.distance || Math.max(upper.distance,lower.distance)>1000) return [];
    return [[id,upper.distance,lower.distance,via(upper),via(lower)]];
  });
}

// Send joints only when both numbered regions are visible on the same sheet.
export function limbHints(branches:Branch[], numbers:Map<string,number>, visible:number[][]) {
  return branches.flatMap(({joint})=>{
    if (!joint) return [];
    const near=numbers.get(joint.proximal), far=numbers.get(joint.distal);
    if (!near || !far || !visible.some(row=>row.includes(near) && row.includes(far))) return [];
    return [[near,far,Math.round(joint.bendDegrees),joint.root==="upper" ? 1 : joint.root==="lower" ? 2 : 0]];
  });
}

export function orientJoints(cuts:WhiteCut[], branches:Branch[]) {
  return cuts.map(cut=>{
    if (!cut.joint) return cut;
    const ids=cut.children.map(g=>g.id);
    const joint=branches.find(b=>b.joint && ids.includes(b.joint.proximal) && ids.includes(b.joint.distal))?.joint;
    if (joint) return {...cut,joint:{...cut.joint,center:joint.center,axis:joint.axis.map(x=>-x),proximal:joint.proximal}};
    // Keep the route-only camera angle separate from verified joint evidence.
    for (const [i,child] of cut.children.entries()) {
      const tip=branches.find(b=>b.target===child.id);
      const near=branches.find(b=>b.target===cut.children[1-i].id);
      if (!tip?.upper || !tip.lower || !near?.upper || !near.lower ||
          tip.upper.via[0]!==near.target || tip.lower.via[0]!==near.target ||
          tip.upper.distance<=near.upper.distance || tip.lower.distance<=near.lower.distance) continue;
      const axis=cut.joint.axis.map(x=>i===1 ? -x : x);
      return {...cut,joint:{...cut.joint,axis,proximal:near.target}};
    }
    return cut;
  });
}
