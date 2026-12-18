import { Vector3 } from "three";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import type { SplitJob, WhiteCut } from "./whiteSplit";
import { sharedEdges } from "./whiteTopology";
import { section as measureSection } from "./whiteLimbJoint";
import { volumeLimbPlanePartition } from "./whiteLimbVolume";

export type CuffPlan = { parent:string; panels:string[]; kind?:"wrist" };
type Mesh = SplitJob["mesh"];
type Link = { a:number; b:number; i:number; j:number; length:number; angle:number };
type Touch = { face:number; panel:number; length:number };

// Measure the actual shared edges, including any third incident triangle.
// Position coincidences and point contacts do not constrain a cuff.
function surface(mesh:Mesh, ids:number[], panels:Group[]) {
  const {vertices,faces}=mesh;
  const point=(i:number)=>new Vector3().fromArray(vertices,3*i);
  const owner=new Int32Array(faces.length/3).fill(-1);
  const normals:Vector3[]=[], area:number[]=[];
  let total=0;
  for (const [i,f] of ids.entries()) {
    if (owner[f]!==-1) return;
    owner[f]=i;
    const a=point(faces[3*f]), b=point(faces[3*f+1]), c=point(faces[3*f+2]);
    const normal=b.sub(a).cross(c.sub(a));
    area.push(normal.length()/2);
    total+=area[i];
    normals.push(normal.normalize());
  }
  if (!(total>0)) return;
  for (const [i,panel] of panels.entries()) for (const f of panel.faceIndices) {
    if (owner[f]!==-1) return;
    owner[f]=-2-i;
  }
  const links:Link[]=[], touches:Touch[]=[];
  const boundary=new Set<number>();
  sharedEdges(vertices.length/3,owner.length,e=>faces[e],(i,j,left,right)=>{
    let a=owner[left], b=owner[right];
    if (a<0) [a,b]=[b,a];
    if (a<0) return;
    const length=point(i).distanceTo(point(j));
    if (!(length>0)) return;
    if (b<0) {
      boundary.add(i); boundary.add(j);
      if (b<-1) touches.push({face:a,panel:-2-b,length});
    } else {
      links.push({a,b,i,j,length,angle:normals[a].angleTo(normals[b])*180/Math.PI});
    }
  });
  return {point,faces,links,touches,boundary,area,total,ids,panelCount:panels.length};
}
type Surface = NonNullable<ReturnType<typeof surface>>;

function components(s:Surface, allow:(edge:Link)=>boolean) {
  const parents=Int32Array.from(s.ids,(_,i)=>i);
  const sizes=s.area.slice();
  function root(i:number) {
    while (i!==parents[i]) {
      parents[i]=parents[parents[i]];
      i=parents[i];
    }
    return i;
  }
  for (const edge of s.links) if (allow(edge)) {
    const a=root(edge.a), b=root(edge.b);
    if (a===b) continue;
    parents[b]=a;
    sizes[a]+=sizes[b];
    sizes[b]=0;
  }
  return {sizes,roots:parents.map((_,i)=>root(i))};
}

function cuff(s:Surface, degrees:number) {
  if (!s.touches.length) return;
  const smooth=components(s,e=>e.angle<degrees);
  const contact=new Float64Array(s.ids.length);
  for (const {face,length} of s.touches) contact[smooth.roots[face]]+=length;
  const base=contact.indexOf(contact.reduce((a,b)=>Math.max(a,b),0));
  const core=(i:number)=>smooth.roots[i]===base;
  // Cross internal shoe creases (laces, sole, heel) as one piece. Only the
  // continuation of the long panel seams is a barrier to this flood.
  // Both sides need at least a tenth of the area to exclude trim and buttons.
  const patches=components(s,e=>!core(e.a) && !core(e.b));
  let tip=-1;
  for (const [i,size] of patches.sizes.entries()) {
    if (!core(i) && size>.1*s.total && (tip<0 || size>patches.sizes[tip])) tip=i;
  }
  if (tip<0 || smooth.sizes[base]<.1*s.total) return;
  const shoe=(i:number)=>patches.roots[i]===tip;
  const rest=components(s,e=>!shoe(e.a) && !shoe(e.b));
  const leg=(i:number)=>rest.roots[i]===rest.roots[base];
  // Permit pre-existing tiny disconnected fragments only. They must still
  // pass the same volume check as the shoe and never serve as a bridge.
  if (rest.sizes[rest.roots[base]]+patches.sizes[tip]<.999*s.total) return;
  const remnants=s.ids.filter((_,i)=>!leg(i) && !shoe(i));
  if (remnants.length) {
    // A non-manifold fin can share a shoe edge without a unique twin.
    // Keep it on that side, but do not absorb unrelated floating triangles.
    const vertices=new Set<number>();
    for (const [i,f] of s.ids.entries()) if (shoe(i)) {
      for (let k=0;k<3;k++) vertices.add(s.faces[3*f+k]);
    }
    for (const f of remnants) {
      let shared=0;
      for (let k=0;k<3;k++) if (vertices.has(s.faces[3*f+k])) shared++;
      if (shared<2) return;
    }
  }
  const ring:[number,number][]=[];
  const odd=new Set<number>();
  let length=0, turn=0;
  for (const e of s.links) if (leg(e.a)!==leg(e.b)) {
    if (!shoe(e.a) && !shoe(e.b)) return;
    ring.push([e.i,e.j]);
    length+=e.length;
    turn+=e.length*e.angle;
    for (const v of [e.i,e.j]) if (!odd.delete(v)) odd.add(v);
  }
  // Require a sharp fold (CYM's 45° seam test). Allow a gap of about
  // one eighth of the perimeter at a panel. The chord is for fitting only.
  if (ring.length<6 || turn<45*length) return;
  if (odd.size) {
    const [a,b]=odd;
    if (odd.size!==2 || !s.boundary.has(a) || !s.boundary.has(b) ||
        s.point(a).distanceTo(s.point(b))>.12*length) return;
    ring.push([a,b]);
  }
  // Reject narrow slits (over 1.5 circular perimeters) and folds warped
  // beyond the quarter-radius band allowed around the OpenSCAD cap.
  const fit=measureSection(ring,s.point);
  if (!fit || Math.max(fit.high,-fit.low)>.25*fit.radius || length>3*Math.PI*fit.radius) return;
  // Require two distinct trouser witnesses, predominantly on the same side.
  const seam=new Float64Array(s.panelCount), leak=new Float64Array(s.panelCount);
  for (const t of s.touches) (leg(t.face) ? seam : leak)[t.panel]+=t.length;
  if (seam.filter((x,i)=>x>=fit.radius && leak[i]<=.1*x).length<2) return;
  return {fit,proximal:leg};
}

// A sleeve can be a single patch. Flood from every real sleeve contact
// up to the largest smooth hand surface and require a closed wrist crease.
function wrist(s:Surface,degrees:number) {
  if (!s.touches.length) return;
  const smooth=components(s,e=>e.angle<degrees);
  const largest=smooth.sizes.indexOf(smooth.sizes.reduce((a,b)=>Math.max(a,b),0));
  if (smooth.sizes[largest]<=s.total/2) return;
  const core=(i:number)=>smooth.roots[i]===largest;
  if (s.touches.some(t=>core(t.face))) return;
  const rest=components(s,e=>!core(e.a) && !core(e.b));
  const root=rest.roots[s.touches[0].face];
  const sleeve=(i:number)=>rest.roots[i]===root;
  if (!s.touches.every(t=>sleeve(t.face)) || rest.sizes[root]<s.total/10) return;
  const edges=s.links.filter(e=>sleeve(e.a)!==sleeve(e.b));
  const length=edges.reduce((n,e)=>n+e.length,0);
  // A single sleeve witness requires a complete loop, with stronger
  // evidence than the two-panel shoe case. No inferred closing chord.
  if (edges.length<6 || edges.reduce((n,e)=>n+e.length*e.angle,0)<60*length) return;
  const fit=measureSection(edges.map(e=>[e.i,e.j]),s.point);
  if (!fit || Math.max(fit.high,-fit.low)>.25*fit.radius || length>3*Math.PI*fit.radius ||
      s.touches.reduce((n,t)=>n+t.length,0)<2*fit.radius) return;
  return {fit,proximal:sleeve};
}

export async function splitWhiteCuff(mesh:Mesh,groups:Group[],plan:CuffPlan,
  render:(source:string)=>Promise<string>):Promise<WhiteCut[]> {
  const group=groups.find(g=>g.id===plan.parent);
  const panels=groups.filter(g=>plan.panels.includes(g.id));
  const hand=plan.kind==="wrist";
  if (!group || new Set(panels.map(g=>g.id)).size<(hand ? 1 : 2) || panels.includes(group)) return [];
  const s=surface(mesh,group.faceIndices,panels);
  if (!s) return [];
  // Check stability across a moderate crease and a softer one. Material
  // changes above 1% of the parent surface leave the original warning intact.
  const cut=hand ? wrist(s,30) : cuff(s,30);
  if (!cut) return [];
  const softer=hand ? wrist(s,20) : cuff(s,20);
  if (!softer) return [];
  const {center,normal,radius}=cut.fit;
  const inside=new Set<number>();
  let changed=0, seedFace=-1, far=0, depth=0, endArea=0;
  for (const [i,f] of s.ids.entries()) {
    if (cut.proximal(i)!==softer.proximal(i)) changed+=s.area[i];
    const centroid=s.point(mesh.faces[3*f]).add(s.point(mesh.faces[3*f+1])).add(s.point(mesh.faces[3*f+2])).divideScalar(3);
    const distance=centroid.sub(center).dot(normal);
    if (!cut.proximal(i)) {
      depth+=s.area[i]*distance;
      endArea+=s.area[i];
      continue;
    }
    inside.add(f);
    if (Math.abs(distance)>Math.abs(far)) { far=distance; seedFace=f; }
  }
  if (changed>.01*s.total || Math.abs(far)<2*radius) return [];
  // Reject a flat sole or a cap. Expect a full diameter of leg and at
  // least a radius of mean depth on the opposite side of the opening.
  if (-Math.sign(far)*depth<radius*endArea) return [];
  if (far<0) normal.negate();
  const partitionPlane={center:center.toArray(),axis:normal.toArray()};
  const regions=await volumeLimbPlanePartition(mesh,group,{...partitionPlane,seedFace,
    rim:{inside,tolerance:.25*radius}},render);
  if (!regions || regions[0].length!==inside.size) return [];
  const evidence={panels:plan.panels,partitionPlane};
  return [{parent:group.id,...(hand ? {wrist:evidence} : {shoe:evidence}),reviewOnly:true,
    children:[regions[1],regions[0]].map((faceIndices,i)=>({
      id:group.id+"/cuff"+i,name:group.name+" · "+(i+1),source:null,faceIndices,
    }))}];
}
