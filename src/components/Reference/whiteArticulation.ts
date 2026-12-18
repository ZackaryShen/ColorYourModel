import { Triangle, Vector3 } from "three";
import type { MeshData } from "../../types/mesh";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import type { BodyAnchor, BodyAnchorPlan } from "./whiteBodyAnchor";
import type { LimbJoint } from "./whiteLimbJoint";
import { measureCutRim, probeBodySections } from "./whiteLimbTrace";
import { traceSkeleton, type Branch } from "./whiteSkeleton";
import type { WhiteCut } from "./whiteSplit";
import { sharedEdges } from "./whiteTopology";

type Point = [number,number,number];
type Mesh = Pick<MeshData,"vertices"|"faces">;
type Side = "upper" | "lower";
type Root = {
  id:string;
  kind:"shoulder"|"hip";
  source:"measured-anchor"|"indexed-path"|"region-path";
};
export type ArticulationContact<T extends "terminal"|"joint"> = {
  state:"supported"|"clearance"|"unknown";
  site:T;
  distance?:number;
  reference?:string;
};

export type WhiteArticulationEvidence = {
  proximal:string;
  distal:string;
  members:string[];
  family:"arm"|"leg"|"unknown";
  root?:Root;
  joint:{center:Point;axis:Point;radius:number;bendDegrees:number};
  sections:{proximal:number;distal:number};
  summary?:"knee"|"ankle"|"wrist"|"mixed-end";
  terminal:"hand-like"|"foot-like"|"unknown";
  contact:ArticulationContact<"terminal">;
  jointContact:ArticulationContact<"joint">;
  object?:{id:string;kind:"elongated-held-object";aspect:number};
};

type Job = {
  mesh:Mesh;
  groups:Group[];
  branches?:readonly Branch[];
  plan:BodyAnchorPlan;
  contacts?:readonly WhiteCut[];
  anchors?:readonly BodyAnchor[];
  propHints?:readonly string[];
};
type Seam = { proximal:string; distal:string; axis:number[]; measured?:LimbJoint };
type Rim = NonNullable<ReturnType<typeof measureCutRim>>;
type Edge = { id:string; edges:number; length:number };
export type ArticulationDeck = { reference:string; normal:Vector3; position:number; faces:number[]; area:number };

const v3 = (a:readonly number[]) => new Vector3().fromArray(a);
const read = (mesh:Mesh, face:number, vertex:number, v:Vector3) => v.fromArray(mesh.vertices,3*mesh.faces[3*face+vertex]);

function meshSpan({vertices}:Mesh) {
  const low=[Infinity,Infinity,Infinity], high=[-Infinity,-Infinity,-Infinity];
  for (let i=0;i<vertices.length;i++) {
    low[i%3]=Math.min(low[i%3],vertices[i]);
    high[i%3]=Math.max(high[i%3],vertices[i]);
  }
  return Math.max(...high.map((x,i)=>x-low[i]));
}

function shapePoints(mesh:Mesh, group:Group) {
  const indexes=new Set<number>();
  for (const face of group.faceIndices) for (let j=0;j<3;j++) indexes.add(mesh.faces[3*face+j]);
  return [...indexes].map(i=>new Vector3().fromArray(mesh.vertices,3*i));
}

function mean(points:Vector3[]) {
  const sum=new Vector3();
  for (const point of points) sum.add(point);
  return sum.divideScalar(points.length || 1);
}

function edgesTo(mesh:Mesh, groups:Group[], wanted:Set<string>) {
  const owners=new Int32Array(mesh.faces.length/3).fill(-1);
  groups.forEach((group,i)=>{for (const face of group.faceIndices) owners[face]=i;});
  const wrapped=groups.map(g=>g.id);
  const result=new Map<string, Map<string,Edge>>();
  const a=new Vector3(), b=new Vector3();
  const push=(left:string,right:string,length:number)=>{
    if (!wanted.has(left)) return;
    const row=result.get(left) ?? new Map<string,Edge>();
    const edge=row.get(right) ?? {id:right,edges:0,length:0};
    edge.edges++; edge.length+=length;
    row.set(right,edge); result.set(left,row);
  };
  sharedEdges(mesh.vertices.length/3,mesh.faces.length/3,e=>mesh.faces[e],(i,j,near,far)=>{
    const l=owners[near], r=owners[far];
    if (l<0 || r<0 || l===r || !wanted.has(wrapped[l]) && !wanted.has(wrapped[r])) return;
    const length=a.fromArray(mesh.vertices,3*i).distanceTo(b.fromArray(mesh.vertices,3*j));
    if (length>0) { push(wrapped[l],wrapped[r],length); push(wrapped[r],wrapped[l],length); }
  });
  return result;
}

function goodRoute(branch:Branch | undefined, side:Side, plan:BodyAnchorPlan) {
  const route=branch?.[side];
  if (!route || route.uncertain || route.root!==plan[side] ||
      plan.exclude.includes(route.root) || plan.uncertain?.includes(route.root) ||
      plan.weakRoots?.includes(route.root)) return;
  return route;
}

function getSeams(job:Job, branches:Branch[], groups:Map<string,Group>) {
  const seams=new Map<string,Seam>();
  const get=(id:string)=>groups.get(id);
  const put=(seam:Seam)=>{
    if (seam.proximal===seam.distal || !get(seam.proximal) || !get(seam.distal) ||
        job.plan.exclude.some(id=>id===seam.proximal || id===seam.distal)) return;
    const key=[seam.proximal,seam.distal].sort().join("\u0000");
    if (!seams.has(key)) seams.set(key,seam);
  };
  for (const {joint} of branches) if (joint) put({...joint,measured:joint});
  for (const cut of job.contacts ?? []) {
    const joint=cut.joint, proximal=joint?.proximal;
    if (!joint || !proximal || cut.children.length!==2) continue;
    const index=cut.children.findIndex(g=>g.id===proximal);
    if (index<0) continue;
    put({proximal,distal:cut.children[1-index].id,axis:joint.axis.map(x=>index===0 ? x : -x)});
  }
  return [...seams.values()];
}

function rootOf(seam:Seam, job:Job, branches:Map<string,Branch>, joins:ReturnType<typeof edgesTo>, radius:number) {
  const proximal=branches.get(seam.proximal), distal=branches.get(seam.distal);
  const measuredSide=seam.measured?.root;
  if (measuredSide) {
    const near=goodRoute(proximal,measuredSide,job.plan), far=goodRoute(distal,measuredSide,job.plan);
    if (near && far && near.root===far.root && far.via[0]===seam.proximal) {
      return {id:near.root,kind:measuredSide==="upper" ? "shoulder" : "hip",source:"indexed-path"} as const;
    }
  }
  const candidates: Root[]=[];
  for (const side of ["upper","lower"] as const) {
    const kind=side==="upper" ? "shoulder" : "hip";
    const anchor=job.anchors?.find(item=>item.kind===kind &&
      (item.limb===seam.proximal || (proximal?.[side]?.via.includes(item.limb) && !proximal[side]?.uncertain)));
    if (anchor) {
      candidates.push({id:anchor.root,kind,source:"measured-anchor"});
      continue;
    }
    const near=goodRoute(proximal,side,job.plan), far=goodRoute(distal,side,job.plan);
    if (!near || !far || near.root!==far.root || far.via[0]!==seam.proximal) continue;
    const opposite=side==="upper" ? "lower" : "upper";
    const competitors=[goodRoute(proximal,opposite,job.plan),goodRoute(distal,opposite,job.plan)];
    const wins=competitors.every((route,i)=>route &&
      (i===0 ? near : far).distance<=.75*route.distance);
    const contact=joins.get(seam.proximal)?.get(near.root);
    const direct=near.via.length===0 && contact && contact.edges>=3 && contact.length>=radius;
    if (wins || direct) candidates.push({id:near.root,kind,source:"indexed-path"});
  }
  if (candidates.length!==1) return;
  return candidates[0];
}

function measureAxis(job:Job, group:Group, rim:Rim, axis:Vector3) {
  const center=v3(rim.center);
  const sections=probeBodySections(job.mesh,[group],center,axis,rim.radius,[.7,1.1,1.55,2,2.45,2.9],new Set())
    .flatMap(row=>row.length===1 ? row : []);
  if (sections.length<2) return;
  const a=v3(sections[0].center), b=v3(sections[sections.length-1].center);
  const tangent=b.sub(a);
  if (tangent.length()<.45*rim.radius || tangent.normalize().dot(axis)<.42) return;
  return {axis:tangent, count:sections.length, start:v3(sections[0].center)};
}

export function measureArticulationDecks(job:Pick<Job,"mesh"|"groups"|"plan">, span=meshSpan(job.mesh)) {
  if (!(span>0 && Number.isFinite(span))) return [];
  const candidates:ArticulationDeck[]=[];
  const a=new Vector3(), b=new Vector3(), c=new Vector3(), n=new Vector3(), edge=new Vector3();
  for (const group of job.groups) {
    if (!job.plan.exclude.includes(group.id) || job.plan.uncertain?.includes(group.id)) continue;
    const bins=new Map<string,ArticulationDeck>();
    for (const face of group.faceIndices) {
      read(job.mesh,face,0,a); read(job.mesh,face,1,b); read(job.mesh,face,2,c);
      n.copy(b).sub(a).cross(edge.copy(c).sub(a));
      const area=n.length()/2;
      if (!(area>0)) continue;
      n.normalize();
      const main=n.toArray().map(Math.abs);
      if (n.getComponent(main.indexOf(Math.max(...main)))<0) n.negate();
      const position=n.dot(a);
      const key=[...n.toArray().map(x=>Math.round(256*x)),Math.round(position/(.001*span))].join(",");
      const entry=bins.get(key) ?? {reference:group.id,normal:n.clone(),position,faces:[],area:0};
      entry.faces.push(face); entry.area+=area; bins.set(key,entry);
    }
    // An actual planar platform must span a visible share of the mesh.
    candidates.push(...[...bins.values()].filter(b=>b.area>=.014*span*span));
  }
  return candidates.sort((a,b)=>b.area-a.area).slice(0,4);
}

function projectInside(mesh:Mesh, deck:ArticulationDeck, samples:Vector3[]) {
  const tri=new Triangle(), p=new Vector3();
  return samples.some(sample=>{
    p.copy(sample).addScaledVector(deck.normal,deck.position-deck.normal.dot(sample));
    return deck.faces.some(f=>{
      read(mesh,f,0,tri.a); read(mesh,f,1,tri.b); read(mesh,f,2,tri.c);
      return tri.containsPoint(p);
    });
  });
}

export function measureArticulationContact<T extends "terminal"|"joint">({mesh,decks,anchor,points,radius,site}:{
  mesh:Mesh;decks:readonly ArticulationDeck[];anchor:Vector3;points:readonly Vector3[];radius:number;site:T;
}): ArticulationContact<T> {
  if (!points.length || !(Number.isFinite(radius) && radius>0)) return {state:"unknown",site};
  const anchorDistance=(deck:ArticulationDeck)=>Math.abs(deck.normal.dot(anchor)-deck.position);
  const exposed=decks.filter(deck=>!decks.some(other=>other!==deck && other.reference===deck.reference &&
    Math.abs(deck.normal.dot(other.normal))>.99 && anchorDistance(other)<anchorDistance(deck)));
  const observed=exposed.flatMap(deck=>{
    if (deck.area<12*radius*radius) return [];
    const side=Math.sign(deck.normal.dot(anchor)-deck.position);
    if (!side) return [];
    let min=Infinity;
    const samples:Vector3[]=[];
    for (const p of points) {
      const distance=side*(deck.normal.dot(p)-deck.position);
      if (distance < min) {
        min=distance;
        if(samples.length>8) samples.pop();
        samples.unshift(p);
      }
    }
    if (min<-.17*radius || !projectInside(mesh,deck,samples)) return [];
    return [{distance:Math.max(0,min),reference:deck.reference}];
  }).sort((a,b)=>a.distance-b.distance);
  const first=observed[0];
  if (!first || observed.some(row=>row.reference!==first.reference && Math.abs(row.distance-first.distance)<radius)) {
    return {state:"unknown",site};
  }
  if (first.distance<=.17*radius) return {state:"supported",site,...first};
  if (first.distance>=.58*radius) return {state:"clearance",site,...first};
  return {state:"unknown",site};
}

function terminalPatch(points:Vector3[], start:Vector3, axis:Vector3, radius:number) {
  const projected=points.map(p=>({p,along:p.clone().sub(start).dot(axis)}));
  const end=projected.reduce((max,q)=>Math.max(max,q.along),-Infinity);
  const patch=projected.filter(p=>p.along>=end-Math.min(2*radius,.47*end)).map(({p})=>p);
  const meanPoint=mean(patch);
  const offset=meanPoint.clone().sub(start).projectOnPlane(axis).length();
  const reach=patch.reduce((max,p)=>Math.max(max,p.clone().sub(meanPoint).projectOnPlane(axis).length()),0);
  return {patch,meanPoint,offset,reach,end};
}

function findHeld(job:Pick<Job,"mesh"|"plan"|"propHints">, hand:Group, groupIndex:Map<string,Group>,
  neighbors:Map<string,Edge> | undefined, radius:number, verified:ReadonlySet<string>) {
  if (!neighbors) return;
  const handPoints=shapePoints(job.mesh,hand), center=mean(handPoints);
  const handSize=handPoints.reduce((max,p)=>Math.max(max,p.distanceTo(center)),0);
  const forbidden=new Set([...job.plan.exclude, ...(job.plan.trunkCandidates ?? []), job.plan.upper, job.plan.lower]);
  for (const {id,edges,length:seam} of [...neighbors.values()].sort((a,b)=>b.length-a.length)) {
    if (edges<3 || seam<.35*radius || forbidden.has(id) || verified.has(id)) continue;
    const item=groupIndex.get(id);
    if (!item) continue;
    const points=shapePoints(job.mesh,item);
    const extreme=(p:Vector3)=>points.reduce((best,q)=>q.distanceToSquared(p)>best.distanceToSquared(p) ? q : best, center);
    const end=extreme(center), start=extreme(end), axis=end.clone().sub(start).normalize();
    const length=start.distanceTo(end);
    let width=0;
    for (const p of points) width=Math.max(width,p.clone().sub(start).projectOnPlane(axis).length());
    const aspect=length/(2*width);
    if (!Number.isFinite(aspect) || aspect<3.3 || length<5*radius ||
        end.distanceTo(center)<2.3*handSize) continue;
    // Contact must be near the hand's own space, not a long neighboring limb.
    if (!points.some(p=>p.distanceTo(center)<=1.15*handSize)) continue;
    return {id,kind:"elongated-held-object" as const,aspect};
  }
}

export function measureArticulationHeldObject(job:Pick<Job,"mesh"|"groups"|"plan"|"propHints">,
  hand:Group, radius:number, verified:ReadonlySet<string>=new Set()) {
  if (!(Number.isFinite(radius) && radius>0)) return;
  return findHeld(job,hand,new Map(job.groups.map(g=>[g.id,g])),
    edgesTo(job.mesh,job.groups,new Set([hand.id])).get(hand.id),radius,verified);
}

export function measureWhiteArticulation(job:Job):WhiteArticulationEvidence[] {
  const span=meshSpan(job.mesh);
  if (!(span>0 && Number.isFinite(span))) return [];
  const groups=new Map(job.groups.map(group=>[group.id,group]));
  const branches=job.branches?.length ? [...job.branches] :
    traceSkeleton(job.mesh,job.groups,job.plan,100/span);
  const seams=getSeams(job,branches,groups);
  if (!seams.length) return [];
  const branchById=new Map(branches.map(b=>[b.target,b]));
  const joins=edgesTo(job.mesh,job.groups,new Set(seams.flatMap(s=>[s.proximal,s.distal])));
  const decks=measureArticulationDecks(job,span);
  // The denser the source mesh, the fewer simultaneous section searches.
  const budget=Math.min(12,Math.max(2,Math.floor(5_000_000/(job.mesh.faces.length/3))));
  const measured=seams.slice(0,budget).flatMap(seam=>{
    const proximal=groups.get(seam.proximal)!, distal=groups.get(seam.distal)!;
    const rim=measureCutRim(job.mesh,proximal,distal,seam.axis);
    if (!rim) return [];
    if (seam.measured && (v3(seam.measured.center).distanceTo(v3(rim.center))>.35*rim.radius ||
        Math.abs(seam.measured.radius-rim.radius)>.3*rim.radius)) return [];
    const axis=v3(rim.axis), radius=rim.radius;
    const near=measureAxis(job,proximal,rim,axis.clone().negate());
    const far=measureAxis(job,distal,rim,axis);
    if (!near || !far) return [];
    const bendDegrees=near.axis.clone().negate().angleTo(far.axis)*180/Math.PI;
    if (!Number.isFinite(bendDegrees) || bendDegrees>130) return [];
    const root=rootOf(seam,job,branchById,joins,radius);
    return [{proximal,distal,rim,near,far,bendDegrees,root}];
  });
  for (const _ of measured) for (const site of measured.filter(site=>!site.root)) {
    const prior=measured.filter(other=>other.root && other.distal.id===site.proximal.id);
    if (prior.length!==1) continue;
    const root=prior[0].root!, side=root.kind==="hip" ? "lower" : "upper";
    const route=branchById.get(site.distal.id)?.[side];
    // The existing distal joint can extend an independently grounded chain,
    // but a contrary known route or missing proximal witness stops it.
    if (!route || route.root!==root.id || route.uncertain || route.via[0]!==site.proximal.id) continue;
    site.root=root;
  }
  const verified=new Set(measured.flatMap(site=>site.root ? [site.proximal.id,site.distal.id] : []));
  const out=measured.map(({proximal,distal,rim,near,far,bendDegrees,root}):WhiteArticulationEvidence=>{
    const radius=rim.radius;
    const family=root?.kind==="shoulder" ? "arm" : root?.kind==="hip" ? "leg" : "unknown";
    const dist=shapePoints(job.mesh,distal);
    const end=terminalPatch(dist,far.start,far.axis,radius);
    const intermediate=seams.some(s=>s.proximal===distal.id) || branches.some(branch=>
      (["upper","lower"] as const).some(side=>goodRoute(branch,side,job.plan)?.via[0]===distal.id) &&
      (joins.get(distal.id)?.get(branch.target)?.edges ?? 0)>=3);
    const footOffset=end.meanPoint.clone().sub(v3(rim.center)).projectOnPlane(near.axis).length();
    const terminal=intermediate ? "unknown" : family==="arm" && end.end<5.4*radius && end.reach>=.65*radius &&
      end.reach<=2.5*radius && end.offset<=radius ? "hand-like" : family==="leg" &&
      footOffset>=.70*radius && end.reach>=.85*radius ? "foot-like" : "unknown";
    const center=v3(rim.center), attachment=root && groups.get(root.id);
    const side=attachment ? mean(shapePoints(job.mesh,attachment)) : near.start;
    const jointPoints=[...shapePoints(job.mesh,proximal),...dist].filter(p=>p.distanceTo(center)<=1.25*radius);
    const jointContact=measureArticulationContact({
      mesh:job.mesh,decks,anchor:side,points:jointPoints,radius,site:"joint",
    });
    const contact=measureArticulationContact({
      mesh:job.mesh,decks,anchor:side,points:intermediate ? [] : end.patch,radius,site:"terminal",
    });
    const object=terminal==="hand-like" ? findHeld(job,distal,groups,joins.get(distal.id),radius,verified) : undefined;
    return {proximal:proximal.id,distal:distal.id,members:[proximal.id,distal.id],family,
      root,joint:{center:v3(rim.center).toArray(),axis:v3(rim.axis).toArray(),radius,bendDegrees},
      sections:{proximal:near.count,distal:far.count},terminal,contact,jointContact,...(object ? {object} : {})};
  });
  for (const row of out) {
    if (row.terminal==="foot-like") row.summary="ankle";
    if (row.terminal==="hand-like") row.summary="wrist";
    if (row.family==="leg" && row.joint.bendDegrees>=30 &&
        out.some(next=>next.proximal===row.distal && next.terminal==="foot-like" && next.root?.id===row.root?.id)) {
      row.summary="knee";
    }
  }
  return out;
}
