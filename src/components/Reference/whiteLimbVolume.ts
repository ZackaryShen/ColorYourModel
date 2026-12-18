import { DoubleSide, Ray, Vector3 } from "three";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import { MeshBVH } from "three-mesh-bvh";
import type { MeshData } from "../../types/mesh";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import { sharedEdges } from "./whiteTopology";
import { MAX_LIMB_TRACE_SECTIONS } from "./whiteLimbTrace";

type Mesh = Pick<MeshData,"vertices"|"faces">;
type Section = { center: readonly number[]; axis: readonly number[]; radius: number; reach: number };
export type LimbCutPlane = { center: readonly number[]; axis: readonly number[] };
type Rim = { inside: ReadonlySet<number>; tolerance: number };
type Volume = { origin: Vector3; scale: number; source: string; atEnd?: (point: Vector3) => boolean };

function positivePrism(center: Vector3, axis: Vector3, reach: number) {
  const x = (Math.abs(axis.x)<.8 ? new Vector3(1,0,0) : new Vector3(0,1,0)).projectOnPlane(axis).normalize();
  const y = new Vector3().crossVectors(axis,x);
  const matrix = [0,1,2].map(i=>[x.getComponent(i),y.getComponent(i),axis.getComponent(i),center.getComponent(i)]);
  matrix.push([0,0,0,1]);
  return `multmatrix(${JSON.stringify(matrix)}) translate([${-reach},${-reach},0]) cube([${2*reach},${2*reach},${reach}]);`;
}

// Keep coordinates local to minimize STL rounding and bound a single sweep by
// the measured section planes. Orient each ring using the preceding frame.
function tube(sections: readonly Section[], entryGap?: { before: Section }, clip?: LimbCutPlane): Volume | undefined {
  if (sections.length < 3 || sections.length > MAX_LIMB_TRACE_SECTIONS) return;
  const first=sections[0], last=sections[sections.length-1];
  const {center, radius: scale} = first;
  if (!(scale > 0)) return;
  const origin = new Vector3().fromArray(center);
  const entryAxis=new Vector3().fromArray(first.axis).normalize();
  const exitAxis=new Vector3().fromArray(last.axis).normalize();
  const foldDepth=entryGap ? Math.min(1.5*scale,
    origin.distanceTo(new Vector3().fromArray(entryGap.before.center))+entryGap.before.radius) : 0;
  const profile=foldDepth ? [{
    ...first,center:origin.clone().addScaledVector(entryAxis,-foldDepth).toArray(),reach:1.45*first.reach,
  },...sections] : sections;
  const points: number[][] = [], faces: number[][] = [];
  const sides = 16;
  const x = new Vector3(), y = new Vector3();
  for (const [i, section] of profile.entries()) {
    const z = new Vector3().fromArray(section.axis).normalize();
    const p = new Vector3().fromArray(section.center).sub(origin).divideScalar(scale);
    // Faceting and changing slopes need clearance around the measured ring.
    // Only witnessed faces and whole qualifying edge fragments use this volume.
    const radius = 1.25 * section.reach / scale;
    if (![...p,...z,radius].every(Number.isFinite) ||
      z.lengthSq() < .99 || !(radius > 0 && radius <= 5)) return;
    if (!i) x.set(Math.abs(z.x)<.8 ? 1 : 0,Math.abs(z.x)<.8 ? 0 : 1,0);
    x.projectOnPlane(z).normalize();
    if (x.lengthSq() < .99) return;
    y.crossVectors(z,x);
    const end = i===0 && !foldDepth ? -1 : i===profile.length-1 ? 1 : 0;
    p.addScaledVector(z,end*.3*section.radius/scale);
    for (let j=0;j<sides;j++) {
      const t=2*Math.PI*j/sides;
      points.push(p.clone().addScaledVector(x,radius*Math.cos(t)).addScaledVector(y,radius*Math.sin(t)).toArray());
      if (!i) continue;
      const a=(i-1)*sides+j, b=(i-1)*sides+(j+1)%sides;
      faces.push([a,a+sides,b],[b,a+sides,b+sides]);
    }
  }
  // OpenSCAD polyhedron expects clockwise vertices when viewed from outside.
  faces.push(Array.from({length:sides},(_,i)=>i));
  faces.push(Array.from({length:sides},(_,i)=>points.length-1-i));
  const exit=new Vector3().fromArray(last.center);
  let source = `polyhedron(points=${JSON.stringify(points)},faces=${JSON.stringify(faces)});`;
  let clippedEnd: ((p: Vector3) => boolean) | undefined;
  if (clip) {
    const worldCenter = new Vector3().fromArray(clip.center);
    const center = worldCenter.clone().sub(origin).divideScalar(scale);
    const axis = new Vector3().fromArray(clip.axis).normalize();
    if (![...center,...axis].every(Number.isFinite) || axis.lengthSq()<.99) return;
    const delta = new Vector3();
    const signed = points.map(point=>delta.fromArray(point).sub(center).dot(axis));
    // The measured plane must cross this tube. Reject a detached or reversed
    // cap before handing a degenerate intersection to OpenSCAD.
    if (Math.min(...signed)>=-1e-5 || Math.max(...signed)<=1e-5) return;
    const reach = 1+Math.max(...points.map(point=>delta.fromArray(point).distanceTo(center)));
    source = `intersection() { ${source} ${positivePrism(center,axis,reach)} }`;
    clippedEnd = p=>Math.abs(delta.copy(p).sub(worldCenter).dot(axis))<=.3*scale;
  }
  return { origin, scale, source,
    atEnd(p: Vector3) {
      const x=p.clone().sub(origin).dot(entryAxis), y=p.clone().sub(exit).dot(exitAxis);
      return clippedEnd?.(p) || foldDepth>0 && x>=-foldDepth && x<=.12*scale || Math.abs(y)<=.3*last.radius;
    },
  };
}

// Confirm that the extracted patch is one manifold-edge component and that
// cutting it has not fragmented its original component. Existing, untouched
// components of the parent stay in the remainder.
function connectedPartition(mesh: Mesh, group: Group, selected: Set<number>,
  withinCap: (face: number)=>boolean) {
  const ids = group.faceIndices;
  const partition = ids.map(face=>selected.has(face));
  const parents = Int32Array.from(ids,(_,i)=>i);
  const crossings: [number,number][] = [];
  function root(i: number) {
    while (parents[i]!==i) {
      parents[i]=parents[parents[i]];
      i=parents[i];
    }
    return i;
  }
  sharedEdges(mesh.vertices.length/3,ids.length,e=>mesh.faces[3*ids[Math.floor(e/3)]+e%3],(_i,_j,a,b)=>{
    if (partition[a]===partition[b]) parents[root(a)]=root(b);
    else crossings.push([a,b]);
  });
  const inside = new Set<number>(), outside = new Map<number,number>();
  for (const [i,on] of partition.entries()) if (on) inside.add(root(i));
  if (inside.size!==1) return;
  for (const [a,b] of crossings) {
    const side=root(partition[a] ? b : a);
    outside.set(side,(outside.get(side) ?? 0)+1);
  }
  if (!outside.size || crossings.length<3) return;
  if (outside.size>1) {
    // An existing cuff or fold can sit just outside the first measured plane.
    // Recover only entire small components bounded by the generated cap, so
    // the original body component remains connected and no fringe is stranded.
    const a=new Vector3(), b=new Vector3(), c=new Vector3();
    const areas=new Map<number,number>();
    for (const [i,face] of ids.entries()) {
      const r=root(i);
      if (!inside.has(r) && !outside.has(r)) continue;
      a.fromArray(mesh.vertices,3*mesh.faces[3*face]);
      b.fromArray(mesh.vertices,3*mesh.faces[3*face+1]);
      c.fromArray(mesh.vertices,3*mesh.faces[3*face+2]);
      areas.set(r,(areas.get(r) ?? 0)+b.sub(a).cross(c.sub(a)).length());
    }
    const core=areas.get(inside.values().next().value!)!;
    const largest=[...outside.keys()].reduce((x,y)=>areas.get(x)!>=areas.get(y)! ? x : y);
    outside.delete(largest);
    const spill=[...outside.keys()].reduce((area,r)=>area+areas.get(r)!,0);
    if (spill>.5*core || spill>.1*areas.get(largest)! || [...outside.values()].some(edges=>edges<3)) return;
    for (const [i,face] of ids.entries()) {
      if (!outside.has(root(i))) continue;
      if (!withinCap(face)) return;
      selected.add(face);
    }
  }
  return [ids.filter(face=>selected.has(face)),ids.filter(face=>!selected.has(face))];
}

export async function volumeLimbPartition(mesh: Mesh, group: Group, segment: {
  faceIndices: Iterable<number>; sections: readonly Section[]; seedFace?: number; entryGap?: { before: Section };
  clip?: LimbCutPlane;
}, render: (source:string)=>Promise<string>) {
  const frame=tube(segment.sections,segment.entryGap,segment.clip);
  if (!frame) return;
  return partitionVolume(mesh,group,frame,new Set(segment.faceIndices),segment.seedFace,render);
}

export async function volumeLimbPlanePartition(mesh: Mesh, group: Group, plane: LimbCutPlane & {
  seedFace: number; faceIndices?: Iterable<number>; rim?: Rim;
}, render: (source: string) => Promise<string>) {
  const origin = new Vector3().fromArray(plane.center);
  const axis = new Vector3().fromArray(plane.axis).normalize();
  if (![...origin,...axis].every(Number.isFinite) || axis.lengthSq()<.99) return;
  // Scale the finite slab to the selected original region, not the scene.
  const offset = new Vector3();
  let extent = 0, low = Infinity, high = -Infinity;
  for (const face of group.faceIndices) for (let k=0;k<3;k++) {
    offset.fromArray(mesh.vertices,3*mesh.faces[3*face+k]).sub(origin);
    extent = Math.max(extent,offset.length());
    const distance = offset.dot(axis);
    low = Math.min(low,distance);
    high = Math.max(high,distance);
  }
  if (!Number.isFinite(extent) || extent<=0 || low>=-.00001*extent || high<=.00001*extent) return;
  const source = positivePrism(new Vector3(),axis,1.01);
  const selected = plane.faceIndices ? new Set(plane.faceIndices) : undefined;
  const rim=plane.rim;
  if (rim && (!(rim.tolerance>0 && rim.tolerance<extent) || selected)) return;
  return partitionVolume(mesh,group,{origin,scale:extent,source},selected,plane.seedFace,render,
    rim && { ...rim, axis });
}

async function partitionVolume(mesh: Mesh, group: Group, frame: Volume, candidates: Set<number> | undefined,
  seedFace: number | undefined, render: (source:string)=>Promise<string>, rim?: Rim & { axis: Vector3 }) {
  const solid=new STLLoader().parse(new TextEncoder().encode(await render(frame.source)).buffer);
  try {
    if (solid.getAttribute("position").count<12) return;
    const tree=new MeshBVH(solid);
    solid.computeBoundingBox();
    const ray=new Ray(new Vector3(),new Vector3(.93,.33,.15).normalize());
    const point=new Vector3();
    const selected=new Set<number>();
    const contains=(face:number, cap=false) => {
      ray.origin.set(0,0,0);
      for (let i=0;i<3;i++) ray.origin.add(point.fromArray(mesh.vertices,3*mesh.faces[3*face+i]));
      ray.origin.divideScalar(3);
      if (cap && !frame.atEnd?.(ray.origin)) return false;
      ray.origin.sub(frame.origin).divideScalar(frame.scale);
      if (!solid.boundingBox!.containsPoint(ray.origin)) return false;
      const hit=tree.raycastFirst(ray,DoubleSide);
      return !!hit?.face && hit.face.normal.dot(ray.direction)>0;
    };
    for (const face of group.faceIndices) {
      if (candidates && !candidates.has(face)) continue;
      const inside=contains(face);
      // Only the narrow cuff band may follow indexed folds instead of the
      // planar STL cap. A disagreement elsewhere invalidates the entire cut.
      const useFace=rim ? rim.inside.has(face) : inside;
      if (rim && inside!==useFace && Math.abs(ray.origin.dot(rim.axis))*frame.scale>rim.tolerance) return;
      if (useFace) selected.add(face);
    }
    if (seedFace!==undefined && !selected.has(seedFace)) return;
    return connectedPartition(mesh,group,selected,face=>contains(face,true));
  } finally {
    solid.dispose();
  }
}
