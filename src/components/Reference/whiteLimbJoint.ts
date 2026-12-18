import { Vector3 } from "three";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import type { MeshData } from "../../types/mesh";
import type { Branch } from "./whiteSkeleton";

type Mesh = Pick<MeshData,"vertices"|"faces">;
type Edge = [number,number];
export type LimbJoint = {
  proximal:string; distal:string;
  center:number[]; axis:number[]; radius:number; bendDegrees:number;
  root?:"upper"|"lower";
};

// Integrate along a single closed index cycle. Edge lengths keep the result
// independent of how finely each part of the boundary was triangulated.
export function section(edges:Edge[], point:(i:number)=>Vector3) {
  const links=new Map<number,number[]>();
  const center=new Vector3();
  let length=0;
  for (const [i,j] of edges) {
    const a=point(i), b=point(j), d=a.distanceTo(b);
    if (!(d>0)) return;
    links.set(i,[...(links.get(i) ?? []),j]);
    links.set(j,[...(links.get(j) ?? []),i]);
    center.addScaledVector(a,d*.5).addScaledVector(b,d*.5);
    length+=d;
  }
  if (links.size<3 || [...links.values()].some(ns=>ns.length!==2)) return;
  center.divideScalar(length);
  const normal=new Vector3();
  const start=edges[0][0];
  let prev=-1, i=start, count=0;
  do {
    const [a,b]=links.get(i)!;
    const j=a===prev ? b : a;
    normal.add(point(i).clone().sub(center).cross(point(j).clone().sub(center)));
    [prev,i]=[i,j];
    count++;
  } while (i!==start && count<links.size);
  const radius=Math.sqrt(normal.length()/(2*Math.PI));
  // Self-cancelling borders are poor cross-sections.
  if (count!==links.size || !(radius>0)) return;
  normal.normalize();
  // Allow irregular cuffs. The radius-relative extent and warp limits reject
  // long slits or scattered loops while tolerating jagged triangle borders.
  let spread=0, low=0, high=0;
  for (const [i,j] of edges) {
    const a=point(i), b=point(j);
    const offset=a.clone().sub(center);
    if (offset.length()>2.8*radius || b.distanceTo(center)>2.8*radius) return;
    const u=normal.dot(offset), v=normal.dot(b.clone().sub(center));
    spread+=a.distanceTo(b)*(u*u+u*v+v*v)/3;
    low=Math.min(low,u,v); high=Math.max(high,u,v);
  }
  if (spread>length*(.8*radius)**2) return;
  return {center,normal,radius,low,high};
}

type Section = NonNullable<ReturnType<typeof section>>;

// Restrict measurements to faces reachable by manifold edges from the neck.
// Nearby disconnected fragments cannot supply one of the witness sections.
function patch({vertices,faces}:Mesh, group:Group, seeds:number[], neck:Section) {
  const edgeKey=(i:number,j:number)=>Math.min(i,j)*(vertices.length/3)+Math.max(i,j);
  const nearby:number[]=[];
  const index=new Map<number,number>();
  const edges=new Map<number,{face:number; start:number; twin?:number}>();
  const adj:number[][]=[];
  const a=new Vector3(), b=new Vector3(), c=new Vector3(), center=new Vector3();
  for (const face of group.faceIndices) {
    a.fromArray(vertices,3*faces[3*face]); b.fromArray(vertices,3*faces[3*face+1]);
    c.fromArray(vertices,3*faces[3*face+2]);
    center.copy(a).add(b).add(c).divideScalar(3);
    const reach=Math.max(center.distanceTo(a),center.distanceTo(b),center.distanceTo(c));
    // Bound the flood to a few seam radii while keeping large crossing triangles.
    if (center.distanceTo(neck.center)>4*neck.radius+reach) continue;
    const k=nearby.length;
    nearby.push(face); index.set(face,k); adj.push([]);
    for (let j=0;j<3;j++) {
      const i=faces[3*face+j], l=faces[3*face+(j+1)%3], key=edgeKey(i,l);
      const first=edges.get(key);
      if (!first) edges.set(key,{face:k,start:i});
      else first.twin=first.twin===undefined && first.start!==i ? k : -1;
    }
  }
  for (const {face,twin} of edges.values()) {
    if (twin===undefined || twin<0) continue;
    adj[face].push(twin); adj[twin].push(face);
  }
  const seed=index.get(seeds[0]);
  if (seed===undefined) return;
  const queue=[seed], seen=new Uint8Array(nearby.length);
  seen[seed]=1;
  for (let i=0;i<queue.length;i++) for (const next of adj[queue[i]]) {
    if (seen[next]) continue;
    seen[next]=1; queue.push(next);
  }
  if (seeds.some(face=>!seen[index.get(face)!])) return;
  const signed=(v:Vector3)=>neck.normal.dot(v.sub(neck.center));
  // Join triangle/plane intersections by the original indexed edge. Folded
  // surfaces can yield multiple loops; reject ambiguous local sections.
  return (height:number) => {
    const points=new Map<number,Vector3>(), contour:Edge[]=[];
    for (const i of queue) {
      const f=3*nearby[i];
      const xs=[faces[f],faces[f+1],faces[f+2]];
      const ds=xs.map(x=>signed(a.fromArray(vertices,3*x))-height);
      if (ds.every(d=>d>0) || ds.every(d=>d<=0)) continue;
      const keys:number[]=[];
      for (let j=0;j<3;j++) {
        const k=(j+1)%3;
        if ((ds[j]>0)===(ds[k]>0)) continue;
        const key=edgeKey(xs[j],xs[k]);
        keys.push(key);
        if (!points.has(key)) points.set(key,new Vector3().fromArray(vertices,3*xs[j])
          .lerp(b.fromArray(vertices,3*xs[k]),ds[j]/(ds[j]-ds[k])));
      }
      contour.push([keys[0],keys[1]]);
    }
    const sample=section(contour,i=>points.get(i)!);
    // Permit moderate taper and growth without accepting a wide body section.
    if (!sample || sample.radius<.5*neck.radius || sample.radius>1.85*neck.radius) return;
    const offset=sample.center.clone().sub(neck.center).addScaledVector(neck.normal,-height);
    if (offset.length()>1.25*neck.radius) return;
    return sample.center;
  };
}

type Evidence = {near:Branch; tip:Branch; boundary:Edge[]; before:number[]; after:number[]; onward:number[]};
const rootSides=["upper","lower"] as const;

export function limbJointCollector(mesh:Mesh, groups:Group[], owners:Int32Array, branches:Branch[]) {
  const indices=new Map(groups.map((g,i)=>[g.id,i]));
  const byTarget=new Map(branches.map(b=>[b.target,b]));
  const key=(a:number,b:number)=>Math.min(a,b)*groups.length+Math.max(a,b);
  const contacts=new Map<number,Evidence>();
  const onward=new Map<number,number>();
  for (const tip of branches) {
    const routes=rootSides.flatMap(side=>tip[side] ? [{side,route:tip[side]!}] : []);
    const nearId=routes[0]?.route.via[0];
    if (!nearId) continue;
    const near=byTarget.get(nearId);
    if (!near || !routes.every(({side,route})=>route.via[0]===near.target &&
        near[side] && route.distance>=near[side]!.distance+2)) continue;
    const a=indices.get(near.target)!, b=indices.get(tip.target)!;
    const links=rootSides.flatMap(side=>near[side]?.via[0] ?? []);
    const witnesses=[...new Set(links)].map(id=>key(a,indices.get(id)!));
    for (const witness of witnesses) onward.set(witness,0);
    contacts.set(key(a,b),{near,tip,boundary:[],before:[],after:[],onward:witnesses});
  }
  if (!contacts.size) return;
  const point=(i:number)=>new Vector3().fromArray(mesh.vertices,3*i);
  return {
    visit(i:number,j:number,left:number,right:number,length:number) {
      const pair=key(owners[left],owners[right]);
      if (onward.has(pair)) onward.set(pair,onward.get(pair)!+length);
      const contact=contacts.get(pair);
      if (!contact) return;
      const nearFirst=owners[left]===indices.get(contact.near.target);
      contact.boundary.push([i,j]);
      contact.before.push(nearFirst ? left : right); contact.after.push(nearFirst ? right : left);
    },
    finish() {
      for (const {near,tip,boundary,before,after,onward:witnesses} of contacts.values()) {
        const neck=section(boundary,point);
        // A thinner onward touch cannot support this anatomical route.
        if (!neck || witnesses.some(pair=>onward.get(pair)!<neck.radius)) continue;
        const a=patch(mesh,groups[indices.get(near.target)!],before,neck);
        const b=patch(mesh,groups[indices.get(tip.target)!],after,neck);
        if (!a || !b) continue;
        const probe=(sample:typeof a, sign:number, reach:number) => {
          // Probe beyond the warped edge at two nearby scales. Offsets are
          // empirical fractions of the seam radius, independent of anatomy.
          const h=Math.max(.65*neck.radius,reach+.15*neck.radius);
          const inner=sample(sign*h), outer=sample(sign*(h+.36*neck.radius));
          if (!inner || !outer) return;
          const innerOffset=inner.sub(neck.center), outerOffset=outer.sub(neck.center);
          // An abrupt change across the two probes makes the local tangent unstable.
          if (innerOffset.angleTo(outerOffset)>Math.PI/6) return;
          return innerOffset;
        };
        const positive=probe(a,1,neck.high), negative=probe(a,-1,-neck.low);
        if (Boolean(positive)===Boolean(negative)) continue;
        const from=(positive ?? negative)!.negate();
        const to=positive ? probe(b,-1,-neck.low) : probe(b,1,neck.high);
        if (!to || (positive ? probe(b,1,neck.high) : probe(b,-1,-neck.low))) continue;
        const bend=from.angleTo(to);
        // Foldbacks offer no stable proximal-to-distal axis across the section.
        if (bend>2*Math.PI/3) continue;
        const supports=(branch:Branch, side:"upper"|"lower")=>{
          const u=branch.upper, l=branch.lower;
          if (!u || !l || u.uncertain || l.uncertain) return false;
          const [nearRoute,farRoute]=side==="upper" ? [u,l] : [l,u];
          return nearRoute.distance<=.75*farRoute.distance && farRoute.distance-nearRoute.distance>2;
        };
        const root=rootSides.find(side=>supports(tip,side) && supports(near,side));
        tip.joint={proximal:near.target,distal:tip.target,center:neck.center.toArray(),
          axis:from.add(to).normalize().toArray(),radius:neck.radius,bendDegrees:bend*180/Math.PI,root};
      }
    },
  };
}
