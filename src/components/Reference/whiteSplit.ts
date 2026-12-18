import { connectedJoint, type Joint } from "./whiteJoint";
import { Vector3 } from "three";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import { traceLimbExtensions } from "./whiteLimbTrace";
import { volumeLimbPartition, volumeLimbPlanePartition, type LimbCutPlane } from "./whiteLimbVolume";
import { anchoredLimbCandidates, type BodyAnchor, type BodyAnchorPlan } from "./whiteBodyAnchor";
import { splitWhiteCuff, type CuffPlan } from "./whiteCuff";
import type { Branch } from "./whiteSkeleton";
import type { MeshData } from "../../types/mesh";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";

type Mesh = Pick<MeshData, "vertices" | "faces">;
export type SplitJob = {
  mode: "white-split"; mesh: Mesh; groups: Group[]; requested: string[]; branches?: Branch[]; exclude?: string[];
  anchorPlan?: BodyAnchorPlan; anchorContacts?: readonly WhiteCut[];
  cuffPlan?: CuffPlan;
};
export type WhiteCut = {
  parent: string; children: Group[]; joint?: Joint; reviewOnly?: true;
  limb?: { proximal: string; distal: string };
  anchor?: BodyAnchor & { partitionPlane: LimbCutPlane };
  wrist?: { panels: string[]; partitionPlane: LimbCutPlane };
  shoe?: { panels: string[]; partitionPlane: LimbCutPlane };
};
type Point = [number, number];

function hullArea(points: Point[]) {
  const turn = (a: Point, b: Point, c: Point) =>
    (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0]);
  const half = (seq: Point[]) => {
    const chain: Point[] = [];
    for (const p of seq) {
      while (chain.length >= 2 && turn(chain[chain.length-2], chain[chain.length-1], p) <= 0)
        chain.pop();
      chain.push(p);
    }
    return chain.slice(0, -1);
  };
  points.sort((a,b) => a[0]-b[0] || a[1]-b[1]);
  const hull = half(points).concat(half(points.reverse()));
  let area = 0;
  for (let i=2; i<hull.length; i++) area += turn(hull[0], hull[i-1], hull[i]);
  return area/2;
}

// Same 30-section search as the offline neck experiment. Intersect triangles
// rather than counting vertices, so retessellating a plane doesn't create a waist.
function waist(mesh: Mesh, group: Group, requested: boolean) {
  const ids = new Set<number>();
  const { vertices, faces } = mesh;
  for (const f of group.faceIndices) for (let j=0; j<3; j++) ids.add(faces[3*f+j]);
  const points = new Map<number,Vector3>();
  const mean = new Vector3();
  for (const id of ids) {
    const p = new Vector3().fromArray(vertices, 3*id);
    points.set(id,p);
    mean.add(p);
  }
  mean.divideScalar(ids.size);
  const rows = [new Vector3(),new Vector3(),new Vector3()];
  for (const p of points.values()) {
    p.sub(mean);
    for (let i=0; i<3; i++) rows[i].addScaledVector(p, p.getComponent(i));
  }
  // Power iteration from all three axes avoids a start orthogonal to the long axis.
  const product = (p: Vector3) => new Vector3(rows[0].dot(p), rows[1].dot(p), rows[2].dot(p));
  const axes = rows.map(start => {
    let axis = start.clone();
    for (let i=0; i<24; i++) axis = product(axis).normalize();
    return axis;
  });
  const z = axes.sort((a,b) => product(b).dot(b)-product(a).dot(a))[0];
  const x = (Math.abs(z.z)<.9 ? new Vector3(0,0,1) : new Vector3(1,0,0)).cross(z).normalize();
  const y = z.clone().cross(x);
  let low = Infinity, high = -Infinity, radius = 0;
  for (const p of points.values()) {
    p.set(p.dot(x), p.dot(y), p.dot(z));
    low = Math.min(low, p.z); high = Math.max(high, p.z);
    radius = Math.max(radius, Math.abs(p.x), Math.abs(p.y));
  }
  if (!(high > low && radius > 0)) return;
  const sections: Point[][] = Array.from({length: 30}, () => []);
  const step = (high-low)/sections.length;
  const vertex = (f: number, j: number) => points.get(faces[3*f+j])!;
  for (const f of group.faceIndices) {
    for (let j=0; j<3; j++) {
      let a = vertex(f,j), b = vertex(f,(j+1)%3);
      if (a.z>b.z) [a,b] = [b,a];
      if (a.z === b.z) continue;
      for (let i=Math.ceil((a.z-low)/step-.5); i<sections.length; i++) {
        const h = low+(i+.5)*step;
        if (h>=b.z) break;
        const t = (h-a.z)/(b.z-a.z);
        sections[i].push([a.x+t*(b.x-a.x), a.y+t*(b.y-a.y)]);
      }
    }
  }
  const area = sections.map(hullArea);
  if (area.some(value => !(value>0))) return;
  // Keep both ends substantial. Unrequested splits require a stronger waist.
  let ratio = requested ? .75 : .5;
  let index = -1;
  for (let i=6; i<24; i++) {
    const relative = area[i]/Math.min(Math.max(...area.slice(0,i)),Math.max(...area.slice(i+1)));
    if (relative < ratio) { index = i; ratio = relative; }
  }
  if (index<0) return;
  return {low, radius, limit:low+(index+.5)*step, vertex};
}

function trimsPastShoulder(mesh: Mesh, previous: WhiteCut, clipped: number[], plane: LimbCutPlane) {
  const before = new Set(previous.children[0].faceIndices);
  const kept = new Set(clipped);
  if (kept.size>=before.size || clipped.some(face=>!before.has(face))) return false;
  const center = new Vector3().fromArray(plane.center);
  const axis = new Vector3().fromArray(plane.axis);
  const point = new Vector3();
  const centroid = new Vector3();
  for (const face of before) {
    if (kept.has(face)) continue;
    centroid.set(0,0,0);
    for (let k=0;k<3;k++) centroid.add(point.fromArray(mesh.vertices,3*mesh.faces[3*face+k]));
    if (centroid.divideScalar(3).sub(center).dot(axis)>=0) return false;
  }
  return true;
}

export async function splitWhiteMesh(job: SplitJob, render: (source:string) => Promise<string>) {
  if (job.cuffPlan) return job.requested.includes(job.cuffPlan.parent)
    ? splitWhiteCuff(job.mesh,job.groups,job.cuffPlan,render) : [];
  if (job.anchorPlan) {
    const allowed = new Map(job.groups.filter(group=>job.requested.includes(group.id)).map(group=>[group.id,group]));
    const candidates = anchoredLimbCandidates({
      mesh:job.mesh,groups:job.groups,branches:job.branches ?? [],plan:job.anchorPlan,
      contacts:job.anchorContacts ?? [],requested:job.requested,
    });
    const previous = new Map((job.anchorContacts ?? []).filter(cut=>cut.limb).map(cut=>[cut.parent,cut]));
    for (const {parent,anchor,segment,plane,clip} of candidates.slice(0,2)) {
      const group = allowed.get(parent);
      const prior = previous.get(parent);
      if (!group || prior && (anchor.kind!=="shoulder" || !clip)) continue;
      try {
        const regions = plane ? await volumeLimbPlanePartition(job.mesh,group,plane,render) :
          segment && clip ? await volumeLimbPartition(job.mesh,group,{...segment,clip},render) : undefined;
        if (!regions) continue;
        const partitionPlane = plane ?? clip;
        if (!partitionPlane || prior && !trimsPastShoulder(job.mesh,prior,regions[0],partitionPlane)) continue;
        return [{
          parent,reviewOnly:true,anchor:{...anchor,
            partitionPlane:{center:partitionPlane.center,axis:partitionPlane.axis}},
          children:regions.map((faceIndices,i)=>({
            id:group.id+"/anchor"+i,name:group.name+" · "+(i+1),faceIndices,source:null,
          })),
        }] satisfies WhiteCut[];
      } catch {
        // Try the next measured partition if OpenSCAD cannot render this one.
      }
    }
    return [];
  }
  if (job.branches) {
    const allowed=new Map(job.groups.filter(g=>job.requested.includes(g.id)).map(g=>[g.id,g]));
    const candidates=traceLimbExtensions(job.mesh,job.groups,job.branches,job.exclude).flatMap(({proximal,distal,segments}) =>
      segments.flatMap(segment=>{
        const group=allowed.get(segment.parent);
        return group ? [{group,segment,limb:{proximal,distal}}] : [];
      }));
    // Test at most two sweeps and return a single optional review cut.
    for (const {group,segment,limb} of candidates.slice(0,2)) {
      const regions=await volumeLimbPartition(job.mesh,group,segment,render).catch(()=>undefined);
      if (regions) return [{parent:group.id,limb,reviewOnly:true,children:regions.map((faceIndices,i)=>({
        id:group.id+"/limb"+i,name:group.name+" · "+(i+1),faceIndices,source:null,
      }))}] satisfies WhiteCut[];
    }
    return [];
  }
  const cuts: WhiteCut[] = [];
  for (const group of job.groups) {
    const fit = waist(job.mesh,group,job.requested.includes(group.id));
    if (!fit) continue;
    const {low, radius, limit, vertex} = fit;
    const r = radius*1.01, bottom = low-radius*.01;
    if (![r,bottom,limit].every(Number.isFinite)) continue;
    // Fixed local-frame slab. AI supplies only an existing region ID, never code.
    const source = `translate([-${r},-${r},${bottom}]) cube([${2*r},${2*r},${limit-bottom}]);`;
    const solid = new STLLoader().parse(new TextEncoder().encode(await render(source)).buffer);
    solid.computeBoundingBox();
    const box = solid.boundingBox!;
    solid.dispose();
    const sides: number[][] = [[],[]];
    const center = new Vector3();
    for (const f of group.faceIndices) {
      center.copy(vertex(f,0)).add(vertex(f,1)).add(vertex(f,2)).divideScalar(3);
      sides[box.containsPoint(center) ? 0 : 1].push(f);
    }
    if (sides.some(s => !s.length)) continue;
    const fitJoint = connectedJoint(job.mesh,sides);
    if (!fitJoint) continue;
    cuts.push({parent:group.id, joint:fitJoint.joint, children:fitJoint.regions.map((faceIndices,i) => ({
      id:group.id+"/cut"+i, name:group.name+" · "+(i+1), faceIndices, source:null,
    }))});
  }
  return cuts;
}
