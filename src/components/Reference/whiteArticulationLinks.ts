import { Vector3 } from "three";
import type { ArticulationJob } from "./whiteArticulationWorker";
import { measureArticulationContact, measureArticulationDecks, measureArticulationHeldObject, type WhiteArticulationEvidence as Evidence } from "./whiteArticulation";
import { measureCutRim } from "./whiteLimbTrace";

// Recover a limb from three consecutive CYM regions when the short section
// probes cannot span a bent joint. A contact alone never supplies its role.
export function measureArticulationLinks(job:ArticulationJob, existing:readonly Evidence[]):Evidence[] {
  const {mesh,groups,plan,joins}=job;
  if (!joins?.length) return [];
  const index=new Map(groups.map(g=>[g.id,g]));
  const blocked=new Set([...plan.exclude,...plan.uncertain ?? []]);
  const links=new Map<string,string[]>();
  function link(a:string,b:string) {
    if (blocked.has(a) || blocked.has(b) || !index.get(a)?.faceIndices.length || !index.get(b)?.faceIndices.length) return;
    if ((a.startsWith("geometry:") || b.startsWith("geometry:")) && a.split(":").slice(0,3).join(":")!==b.split(":").slice(0,3).join(":")) return;
    const row=links.get(a) ?? [];
    row.push(b); links.set(a,row);
  }
  // Three separate manifold edges reject single-vertex and edge-only contact.
  for (const {a,b,edges,length} of joins) if (edges>=3 && length>0) { link(a,b); link(b,a); }
  const neighbors=(id:string)=>links.get(id) ?? [];
  const decks=measureArticulationDecks(job);
  const shapes=new Map<string,ReturnType<typeof shape>>();
  function shape(id:string) {
    const group=index.get(id)!;
    const indices=new Set<number>();
    for (const f of group.faceIndices) for (let i=0;i<3;i++) indices.add(mesh.faces[3*f+i]);
    const points=Array.from(indices,i=>new Vector3().fromArray(mesh.vertices,3*i));
    const center=new Vector3();
    for (const p of points) center.add(p);
    center.divideScalar(points.length || 1);
    const far=(q:Vector3)=>points.reduce((a,b)=>q.distanceToSquared(a)>q.distanceToSquared(b) ? a : b);
    const a=far(center), span=a.distanceTo(far(a));
    return {group,points,center,span};
  }
  function get(id:string) {
    if (!shapes.has(id)) shapes.set(id,shape(id));
    return shapes.get(id)!;
  }
  const results:Evidence[]=[];
  const body=new Set([plan.upper,plan.lower,...plan.trunkCandidates ?? []].filter((id):id is string=>!!id));
  const legs=new Set(plan.legTips), arms=new Set(plan.armTips);
  const taken=new Set<string>();
  for (const root of body) for (const first of neighbors(root)) {
    const family=legs.has(first) ? "leg" : arms.has(first) ? "arm" : undefined;
    if (!family || body.has(first) || legs.has(first) && arms.has(first)) continue;
    const leg=family==="leg";
    if (leg ? root!==plan.lower : root===plan.lower) continue;
    const tips=leg ? legs : arms;
    const follow=(id:string,prev:string)=>neighbors(id).filter(n=>n!==prev && !body.has(n) && tips.has(n));
    const mid=follow(first,root);
    if (mid.length!==1) continue;
    const second=mid[0], ends=follow(second,first);
    if (ends.length!==1) continue;
    const end=ends[0];
    if (end===first || taken.has(end) || follow(end,second).length || neighbors(root).includes(end)) continue;
    const a=get(first), b=get(second), c=get(end);
    const near=b.center.clone().sub(a.center), far=c.center.clone().sub(b.center);
    const rim=measureCutRim(mesh,b.group,c.group,far.toArray());
    if (!rim || b.span<2*rim.radius || c.span>7*rim.radius || c.span<1.3*rim.radius) continue;
    const attachment=get(root).center;
    const seam=new Vector3().fromArray(rim.center);
    const toward=seam.clone().sub(b.center);
    const terminal=c.center.clone().sub(seam);
    // A folded ankle shifts the shin centroid toward the seam. Check
    // separation on both sides instead of requiring a straight shaft.
    const normal=far.clone().normalize();
    if (far.length()<1.5*rim.radius || Math.min(toward.dot(normal),terminal.dot(normal))<.35*rim.radius) continue;
    // Shape limits are ratios to the measured opening. These loose bounds
    // permit boots and gloves but reject long shafts and torso fragments.
    const contact=measureArticulationContact({mesh,decks,anchor:attachment,points:c.points,radius:rim.radius,site:"terminal"});
    const chain:Evidence={
      family,root:{kind:leg?"hip":"shoulder",id:root,source:"region-path"},
      proximal:second,distal:end,members:[first,second,end],
      joint:{center:new Vector3().fromArray(rim.center).toArray(),axis:far.normalize().toArray(),radius:rim.radius,
        bendDegrees:toward.angleTo(terminal)*180/Math.PI},
      sections:{proximal:0,distal:0},terminal:leg?"foot-like":"hand-like",
      contact,jointContact:{state:"unknown",site:"joint"},summary:leg?"ankle":"wrist",
    };
    if (!leg && neighbors(end).some(id=>!arms.has(id) && !legs.has(id) && !body.has(id))) {
      chain.object=measureArticulationHeldObject(job,c.group,rim.radius,new Set([...legs,...arms]));
    }
    taken.add(end);
    if (!existing.some(e=>e.distal===end && e.family===family && e.terminal===chain.terminal &&
      e.contact.state===contact.state && e.object?.id===chain.object?.id)) results.push(chain);
    if (!leg || !decks.length) continue;
    const hinge=measureCutRim(mesh,a.group,b.group,near.toArray());
    if (!hinge) continue;
    const pivot=new Vector3().fromArray(hinge.center);
    const u=pivot.clone().sub(a.center), v=b.center.clone().sub(pivot);
    const angle=u.angleTo(v)*180/Math.PI;
    if (Math.min(u.length(),v.length())<hinge.radius || angle<45 || angle>150) continue;
    const patch=[...a.points,...b.points].filter(p=>p.distanceTo(pivot)<1.65*hinge.radius);
    const jointContact=measureArticulationContact({mesh,decks,anchor:attachment,points:patch,radius:hinge.radius,site:"joint"});
    if (jointContact.state==="supported") results.push({...chain,proximal:first,distal:second,
      joint:{center:pivot.toArray(),axis:near.normalize().toArray(),radius:hinge.radius,bendDegrees:angle},
      terminal:"unknown",summary:"knee",contact:{state:"unknown",site:"terminal"},jointContact});
  }
  return results;
}
