import { Vector3 } from "three";
import type { MeshData } from "../../types/mesh";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import { deriveBodyAnchors, type BodyAnchor, type BodyAnchorPlan } from "./whiteBodyAnchor";
import { measureCutRim, probeBodySections, traceLimbExtensions } from "./whiteLimbTrace";
import { traceSkeleton, type Branch } from "./whiteSkeleton";
import type { WhiteCut } from "./whiteSplit";

type Point = [number, number, number];
type Mesh = Pick<MeshData, "vertices" | "faces">;
type Footprint = {center: Point; members: string[]; area: number; owners: Map<string, number>};
type LegSupport = {members: string[]; center: Point};
type Pair<T> = [T,T];

export type ReverseEvidencePlan = BodyAnchorPlan & {legHints?: string[]};
export type ReverseLimbEvidence = {
  proximal: string;
  distal: string;
  members: string[];
  hips: Pair<BodyAnchor>;
  legSupports: Pair<LegSupport>;
  extraContact: {member: string; center: Point};
  labels?: {proximal: "forearm"; distal: "hand"};
  upperWitness?: {
    proximalTube: {members: string[]; sections: number; length: number};
    terminal: {kind: "compact-end"; reachRatio: number; relativeArea: number};
  };
};

type Job = {
  mesh: Mesh;
  groups: Group[];
  branches?: Branch[];
  plan: ReverseEvidencePlan;
  contacts?: readonly WhiteCut[];
};

const vec = (p: readonly number[]) => new Vector3().fromArray(p);
const assembly = (id: string) => id.startsWith("geometry:") ? id.split(":").slice(0,3).join(":") : id;

function measureFootprints(mesh: Mesh, groups: Group[], support: NonNullable<NonNullable<WhiteCut["joint"]>["support"]>) {
  const witnesses = support.witnesses;
  if (!witnesses || witnesses.length !== support.boxes.length) return [];
  const faceOwners = new Map<number, string>();
  const touched = new Set(witnesses.flatMap(slices => slices.flatMap(edges => edges.map(([face]) => face))));
  for (const {id, faceIndices} of groups) for (const face of faceIndices) {
    if (touched.has(face)) faceOwners.set(face, faceOwners.has(face) ? "" : id);
  }
  const centroid = new Vector3(), p = new Vector3();
  return witnesses.map((slices, index): Footprint | undefined => {
    if (slices.length !== 2 || slices.some(edges=>!edges.length)) return;
    const [,,,width,height] = support.boxes[index];
    if (!(width > 0 && height > 0)) return;
    const measures = slices.map(edges => {
      const owners = new Map<string, number>();
      const center = new Vector3();
      let length = 0;
      for (const [face, span] of edges) {
        if (!Number.isFinite(span) || span <= 0 || face < 0 || 3*face+2 >= mesh.faces.length) continue;
        const id = faceOwners.get(face);
        if (id) owners.set(id, (owners.get(id) ?? 0) + span);
        length += span;
        centroid.set(0,0,0);
        for (let j=0;j<3;j++) centroid.add(p.fromArray(mesh.vertices, 3*mesh.faces[3*face+j]));
        center.addScaledVector(centroid, span/3);
      }
      return {owners, center, length};
    });
    if (measures.some(x=>!(x.length>0))) return;
    const [a,b] = measures;
    const owners = new Map([...a.owners].flatMap(([id,n])=>{
      const share = Math.min(n/a.length, (b.owners.get(id) ?? 0) / b.length);
      return share >= .12 ? [[id,share] as const] : [];
    }));
    const center = a.center.divideScalar(a.length).add(b.center.divideScalar(b.length)).multiplyScalar(.5);
    return {owners, members:[...owners.keys()], center:center.toArray(), area:width*height};
  });
}

function spread(mesh: Mesh) {
  const low = [Infinity,Infinity,Infinity], high = [-Infinity,-Infinity,-Infinity];
  for (let i=0;i<mesh.vertices.length;i++) {
    const v=mesh.vertices[i], j=i%3;
    low[j]=Math.min(v,low[j]); high[j]=Math.max(v,high[j]);
  }
  return Math.max(...high.map((x,i)=>x-low[i]));
}

function sharedTrunk(job: Job, plan: ReverseEvidencePlan, candidates: Pair<string[]>) {
  if (!plan.lower) return [];
  const scale = spread(job.mesh);
  if (!Number.isFinite(scale) || scale <= 0) return [];
  const branches = traceSkeleton(job.mesh, job.groups, {...plan,upper:undefined,captureAnchors:true},100/scale);
  const blocked = new Set([...plan.exclude,...plan.uncertain ?? [], ...plan.tips, plan.lower]);
  const routeMap = new Map(branches.flatMap(branch => {
    const route=branch.lower;
    if (!route?.samples || route.uncertain) return [];
    const contacts = new Map<string, number>();
    for (const [i, sample] of route.samples.entries()) {
      const next = route.samples[i+1];
      if (!next || blocked.has(sample.region)) continue;
      const length = vec(sample.point).distanceTo(vec(next.point));
      contacts.set(sample.region,(contacts.get(sample.region) ?? 0)+length);
    }
    return [[branch.target,contacts] as const];
  }));
  const bilateral = new Map<string,number>();
  for (const a of candidates[0]) for (const b of candidates[1]) {
    if (a===b) continue;
    for (const [id,x] of routeMap.get(a) ?? []) {
      const n=Math.min(x,routeMap.get(b)?.get(id) ?? 0);
      // A shared torso span needs more than the incidental contacts rejected
      // by the indexed route tracer. It cannot contain either supported tip.
      if (n >= .06*scale) bilateral.set(id,Math.max(n,bilateral.get(id) ?? 0));
    }
  }
  return [...bilateral.keys()].sort((a,b)=>bilateral.get(b)!-bilateral.get(a)!);
}

function independentFeet(job: Job, feet: Pair<Footprint>, contact: Footprint, junction: string[]) {
  const {plan} = job;
  const excluded = new Set([...plan.exclude,...junction,...contact.members]);
  const uncertain = new Set(plan.uncertain);
  const labels = new Set([...plan.legHints ?? [],...plan.legTips ?? []]);
  const candidates = feet.map(foot => [...foot.owners].flatMap(([id,share]) =>
    labels.has(id) && assembly(id)===assembly(junction[0]) && !excluded.has(id) &&
      (!uncertain.has(id) || share > .55) ? [id] : [])) as Pair<string[]>;
  if (candidates.some(ids=>!ids.length)) return;
  const tips = [...new Set(candidates.flat())];
  // A conflicting label can only be downgraded for the directly measured
  // owner of a support contour, never for a region traversed on the way.
  const recovery = {...plan, armTips:[], legTips:tips, tips,
    uncertain:[...uncertain].filter(id=>!tips.includes(id))};
  let anchors = deriveBodyAnchors({...job,plan:recovery});
  const match = () => {
    for (const left of anchors) for (const right of anchors) {
      if (left.kind !== "hip" || right.kind !== "hip" || left.root!==right.root || left.limb===right.limb ||
          !candidates[0].includes(left.limb) || !candidates[1].includes(right.limb) ||
          feet[0].members.includes(right.limb) || feet[1].members.includes(left.limb)) continue;
      return [left,right] as Pair<BodyAnchor>;
    }
  };
  const initial=match();
  if (initial) return initial;
  const inferred=sharedTrunk(job,recovery,candidates);
  if (!inferred.length) return;
  anchors=deriveBodyAnchors({...job,plan:{...recovery,
    trunkCandidates:[...new Set([...recovery.trunkCandidates ?? [],...inferred.slice(0,2)])]}});
  return match();
}

function opposedWidths(mesh: Mesh, distal: Group, axis: Vector3, plane: Vector3) {
  const x = new Vector3(Math.abs(axis.x) < .8 ? 1 : 0,Math.abs(axis.x) < .8 ? 0 : 1,0);
  x.projectOnPlane(axis).normalize();
  const y = new Vector3().crossVectors(axis,x);
  const samples: {position: Vector3; length:number}[]=[];
  const verts=[new Vector3(),new Vector3(),new Vector3()];
  const signed=[0,0,0], center=new Vector3();
  let total=0;
  for (const face of distal.faceIndices) {
    for (let j=0;j<3;j++) signed[j]=verts[j].fromArray(mesh.vertices,3*mesh.faces[3*face+j]).sub(plane).dot(axis);
    if (signed.every(d=>d>0) || signed.every(d=>d<=0)) continue;
    const crossing: Vector3[]=[];
    for (let j=0;j<3;j++) {
      const k=(j+1)%3;
      if ((signed[j]>0)===(signed[k]>0)) continue;
      crossing.push(verts[j].clone().lerp(verts[k],signed[j]/(signed[j]-signed[k])));
    }
    if (crossing.length!==2) continue;
    const [a,b]=crossing, length=a.distanceTo(b);
    if (!(length>0)) continue;
    const position=a.add(b).multiplyScalar(.5);
    center.addScaledVector(position,length);
    samples.push({position,length});
    total+=length;
  }
  if (samples.length<8 || !(total>0)) return;
  center.divideScalar(total);
  const quadrants=[0,0,0,0];
  for (const {position,length} of samples) {
    position.sub(center);
    quadrants[2*Number(position.dot(x)>0)+Number(position.dot(y)>0)]+=length;
  }
  if (quadrants.some(weight=>weight<.10*total)) return;
  const dirs=[x,y,x.clone().add(y).normalize(),x.clone().sub(y).normalize()];
  const widths=dirs.map(direction=>{
    const ordered=samples.map(({position,length})=>({p:position.dot(direction),length}))
      .sort((a,b)=>a.p-b.p);
    let low=ordered[0].p, high=ordered[ordered.length-1].p, sum=0;
    for (const s of ordered) {
      sum+=s.length;
      if (sum<=.1*total) low=s.p;
      if (sum>=.9*total) {high=s.p;break;}
    }
    return high-low;
  });
  return {minor:Math.min(...widths),major:Math.max(...widths),center:center.add(plane)};
}

function compactEnd(job: Job, distal: Group, joint: NonNullable<ReturnType<typeof measureCutRim>>,
  contact: Footprint, feet: Pair<Footprint>) {
  const origin = vec(joint.center);
  const direction = vec(contact.center).sub(origin);
  const span = direction.length() / joint.radius;
  const axis = direction.normalize();
  const relativeArea = contact.area / Math.min(...feet.map(foot=>foot.area));
  // At most half the footprint of either observed foot, with a projected
  // span bounded in units of this measured rim. These gates reject a wide
  // sole and a narrow rod without estimating absolute hand dimensions.
  if (relativeArea > .55 || span < 1.5 || span > 7 || axis.dot(vec(joint.axis)) < .7) return;
  const sections = probeBodySections(job.mesh,job.groups,origin,axis,joint.radius,
    Array.from({length:Math.ceil(span/.4)},(_,i)=>.6+i*.4),new Set(job.plan.exclude))
    .map(row=>row.filter(section=>section.owner===distal.id));
  const stable = sections.flatMap(row=>row.length===1 ? row : []);
  if (stable.length < 4) return;
  const wider = stable.reduce((best,row)=>row.radius>best.radius ? row : best);
  const reachRatio = wider.reach/wider.radius;
  // The wrist expands into the end shape over several closed contours.
  // Near a fused deck or effect we need opposed original surface samples,
  // since a single open arc cannot prove taper at the tip.
  // A 17% rise clears small section jitter. A reach well above the equivalent
  // radius is evidence of a flattened or elongated object.
  if (wider.radius < 1.17*joint.radius || reachRatio > 1.65 ||
      stable.indexOf(wider) < 1 ||
      stable.some(row=>vec(row.center).sub(origin).projectOnPlane(axis).length() > 1.6*joint.radius)) return;
  const broad = vec(wider.center).sub(origin).dot(axis) / joint.radius;
  const profile = Array.from({length:Math.ceil((span-broad)/.35)},(_,i)=>broad+i*.35)
    .map(offset=>opposedWidths(job.mesh,distal,axis,origin.clone().addScaledVector(axis,offset*joint.radius)));
  const widths = profile.filter((row): row is NonNullable<typeof row>=>!!row);
  if (widths.length<4) return;
  const rounded=widths.reduce((best,row)=>row.minor*row.major>best.minor*best.major ? row : best);
  const later=widths.slice(widths.indexOf(rounded)+1);
  // Both widths must shrink in repeated slices. A one-sided fold or a
  // single tessellation gap cannot provide that vote.
  if (rounded.major/rounded.minor>1.65 || later.filter(row=>
    row.major<.93*rounded.major && row.minor<.93*rounded.minor &&
    row.center.clone().sub(rounded.center).projectOnPlane(axis).length()<joint.radius).length<2) return;
  return {kind:"compact-end" as const,reachRatio,relativeArea};
}

function connectedBody(job: Job, proximal: string, hip: BodyAnchor) {
  if (assembly(proximal)!==assembly(hip.limb)) return false;
  const size=spread(job.mesh);
  return size > 0 && traceSkeleton(job.mesh,job.groups,{...job.plan,upper:undefined,lower:hip.root,
    tips:[proximal],captureAnchors:false},100/size).some(branch=>branch.lower?.root===hip.root);
}

export function measureWhiteReverseEvidence(job: Job): ReverseLimbEvidence[] {
  const groups = new Map(job.groups.map(group=>[group.id,group]));
  const results = new Map<string,ReverseLimbEvidence>();
  for (const cut of job.contacts ?? []) {
    const joint=cut.joint, support=joint?.support;
    if (!joint || !support || cut.children.length!==2) continue;
    const [proximal,distal]=[groups.get(cut.children[1-support.end]?.id),groups.get(cut.children[support.end]?.id)];
    if (!proximal || !distal || job.plan.exclude.some(id=>id===proximal.id || id===distal.id)) continue;
    const points=measureFootprints(job.mesh,job.groups,support);
    const local=points.filter((foot,i)=>foot && support.boxes[i][0]===1);
    if (local.length!==1) continue;
    const [extra]=local;
    if (!extra || !(extra.owners.get(distal.id)! > .5)) continue;
    const hints=new Set([...job.plan.legTips ?? [],...job.plan.legHints ?? []]);
    const feet=points.filter((foot,i): foot is Footprint=>!!foot && support.boxes[i][0]===0 &&
      foot.area>=1.65*extra.area && foot.members.some(id=>assembly(id)===assembly(distal.id) && hints.has(id)))
      .sort((a,b)=>b.area-a.area).slice(0,3);
    const direction=joint.axis.map(x=>support.end===1 ? x : -x);
    const rim=measureCutRim(job.mesh,proximal,distal,direction);
    if (!rim) continue;
    const measured=job.branches?.find(branch=>branch.joint?.proximal===proximal.id &&
      branch.joint.distal===distal.id)?.joint;
    const usable=measured && vec(measured.center).distanceTo(vec(rim.center)) < .25*rim.radius &&
      Math.abs(measured.radius-rim.radius)<.2*rim.radius && vec(rim.axis).dot(vec(measured.axis))>.8;
    if (usable && measured.root==="lower") continue;
    for (const [i,a] of feet.entries()) for (const b of feet.slice(i+1)) {
      // The raster supplied separate closed footprints at both heights.
      // Refuse a configuration sharing owning parts or one less than a notch away.
      if (a.members.some(id=>b.members.includes(id)) ||
          [a,b].some(foot=>foot.members.some(id=>extra.members.includes(id)) ||
            vec(foot.center).distanceTo(vec(extra.center)) < 2*rim.radius)) continue;
      const feetPair: Pair<Footprint>=[a,b];
      const hips=independentFeet(job,feetPair,extra,[proximal.id,distal.id]);
      if (!hips || !connectedBody(job,proximal.id,hips[0])) continue;
      const basis: ReverseLimbEvidence={
        proximal:proximal.id,distal:distal.id,members:[proximal.id,distal.id],
        hips,
        legSupports:feetPair.map(({members,center})=>({members,center})) as Pair<LegSupport>,
        extraContact:{member:distal.id,center:extra.center},
      };
      const uncertain=job.plan.uncertain ?? [];
      const terminal=!usable || uncertain.includes(proximal.id) || uncertain.includes(distal.id) ? undefined :
        compactEnd(job,distal,rim,extra,feetPair);
      if (terminal && measured) {
        const branch: Branch = {target:distal.id,joint:measured};
        const trunk=[...hips.map(hip=>hip.root),...hips.map(hip=>hip.limb)];
        const path=traceLimbExtensions(job.mesh,job.groups,[branch],[...job.plan.exclude,...trunk])[0];
        const segments=path?.segments.filter(segment=>segment.entryGap);
        const continuation=segments?.find(segment=>segment.sections.length>=4);
        if (continuation) {
          const {sections,parent}=continuation;
          const length=sections.reduce((sum,s,j)=>j ? sum+vec(s.center).distanceTo(vec(sections[j-1].center)) : sum,0);
          if (length>=1.5*rim.radius) {
            basis.upperWitness={proximalTube:{members:[proximal.id,parent],sections:sections.length,length},terminal};
            basis.labels={proximal:"forearm",distal:"hand"};
          }
        }
      }
      const previous=results.get(proximal.id);
      if (!previous || (!previous.upperWitness && basis.upperWitness)) results.set(proximal.id,basis);
    }
  }
  return [...results.values()];
}
