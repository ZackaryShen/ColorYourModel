import { Vector3 } from "three";
import type { GeometryPreviewGroup } from "./geometryPreview";
import type { Names, WhiteName } from "./whiteReview";
import type { WhiteCut } from "./whiteSplit";
import type { Join, Topology, TopologyJob } from "./whiteTopology";
import { term } from "./whiteVocabulary";

type Mesh = TopologyJob["mesh"];
type Pair = [surface: string, base: string];

// This vocabulary describes the platform itself. Mounts, sockets, rocks and
// nearby anatomy are separate parts even when the words include "base".
const baseName = /^(?:底座(?:底面|上缘|顶面|下缘|侧沿|侧缘|侧边|侧面|边缘)?|地台(?:底面)?|展示台(?:底面)?|平台(?:底面)?|(?:(?:display )?(?:base|platform)|pedestal|plinth)(?: (?:underside|bottom|top|rim|side(?: edge)?))?|(?:underside|bottom|top|rim|side(?: edge)?) of (?:the )?(?:base|platform|pedestal|plinth))$/;

export function whiteSupportSurfaces(topology: Topology, passes: readonly Names[],
  rows: ReadonlyMap<string,WhiteName>, cuts: readonly WhiteCut[]) {
  const excluded = new Set(cuts.flatMap(cut=>[cut.parent,...cut.children.map(child=>child.id)]));
  for (const pass of passes) for (const id of pass.split) excluded.add(id);
  const votes = (id: string) => {
    const row = rows.get(id);
    if (!row || excluded.has(id) || row.poseConflict || row.skeletalConflict || row.mixedEnd) return 0;
    if (row.choices.some(label=>!baseName.test(term(label))) ||
      row.suggested && !baseName.test(term(row.suggested))) return 0;
    return passes.filter(pass=>baseName.test(term(pass.names.get(id) ?? ""))).length;
  };
  return new Set((topology.supportPairs ?? []).flatMap(([surface,base])=>
    votes(surface)>=1 && votes(base)>=2 ? [surface] : []));
}

function triangles(mesh: Mesh, faceIds: number[], visit: (a: Vector3, b: Vector3, c: Vector3, i: number) => void) {
  const {vertices,faces} = mesh;
  const a=new Vector3(), b=new Vector3(), c=new Vector3();
  faceIds.forEach((face,i)=>visit(a.fromArray(vertices,3*faces[3*face]),
    b.fromArray(vertices,3*faces[3*face+1]),c.fromArray(vertices,3*faces[3*face+2]),i));
}

function surfaceArea(mesh: Mesh, faces: number[]) {
  const normal=new Vector3(), ab=new Vector3(), ac=new Vector3(), cross=new Vector3();
  let area=0;
  triangles(mesh,faces,(a,b,c)=>{
    cross.crossVectors(ab.subVectors(b,a),ac.subVectors(c,a));
    area+=cross.length();
    normal.add(cross);
  });
  return {normal,area:area/2};
}

function surfaceFrame(mesh: Mesh, faces: number[], summary: ReturnType<typeof surfaceArea>) {
  const {area}=summary;
  // The area-weighted normal rejects closed volumes and heavily curled sheets.
  if (!(area>0) || summary.normal.length()<.92*2*area) return;
  const normal=summary.normal.clone().normalize();
  const origin=new Vector3(), u=new Vector3();
  const {vertices,faces:indices}=mesh;
  for (const face of faces) {
    origin.fromArray(vertices,3*indices[3*face]);
    u.fromArray(vertices,3*indices[3*face+1]).sub(origin).projectOnPlane(normal);
    if (u.lengthSq()<=1e-8*area) continue;
    u.normalize();
    return {origin,u,v:new Vector3().crossVectors(normal,u),normal};
  }
}

function projection(mesh: Mesh, faces: number[], frame: NonNullable<ReturnType<typeof surfaceFrame>>) {
  const projected=new Float64Array(faces.length*6);
  const min=[Infinity,Infinity,Infinity], max=[-Infinity,-Infinity,-Infinity];
  const p=new Vector3();
  let area=0;
  triangles(mesh,faces,(a,b,c,i)=>{
    for (const [j,point] of [a,b,c].entries()) {
      p.subVectors(point,frame.origin);
      const xyz=[frame.u.dot(p),frame.v.dot(p),frame.normal.dot(p)];
      for (let k=0;k<3;k++) {
        min[k]=Math.min(min[k],xyz[k]);
        max[k]=Math.max(max[k],xyz[k]);
      }
      projected[6*i+2*j]=xyz[0];
      projected[6*i+2*j+1]=xyz[1];
    }
    const j=6*i, ax=projected[j], ay=projected[j+1];
    area+=Math.abs((projected[j+2]-ax)*(projected[j+5]-ay) - (projected[j+3]-ay)*(projected[j+4]-ax))/2;
  });
  return {projected,min,max,area};
}

type Projection = ReturnType<typeof projection>;
const GRID = 48;
function rasterize({projected}: Projection, lo: number[], hi: number[]) {
  const pixels=new Uint8Array(GRID*GRID);
  const x=(value: number)=>GRID*(value-lo[0])/(hi[0]-lo[0]);
  const y=(value: number)=>GRID*(value-lo[1])/(hi[1]-lo[1]);
  const edge=(ax: number, ay: number, bx: number, by: number, px: number, py: number) =>
    (bx-ax)*(py-ay) - (by-ay)*(px-ax);
  for (let i=0;i<projected.length;i+=6) {
    const ax=x(projected[i]), ay=y(projected[i+1]);
    const bx=x(projected[i+2]), by=y(projected[i+3]);
    const cx=x(projected[i+4]), cy=y(projected[i+5]);
    const signedArea=edge(ax,ay,bx,by,cx,cy);
    if (Math.abs(signedArea)<1e-8) continue;
    const sign=Math.sign(signedArea);
    const x0=Math.max(0,Math.ceil(Math.min(ax,bx,cx)-.5)), x1=Math.min(GRID-1,Math.floor(Math.max(ax,bx,cx)-.5));
    const y0=Math.max(0,Math.ceil(Math.min(ay,by,cy)-.5)), y1=Math.min(GRID-1,Math.floor(Math.max(ay,by,cy)-.5));
    for (let py=y0;py<=y1;py++) for (let px=x0;px<=x1;px++) {
      if (sign*edge(ax,ay,bx,by,px+.5,py+.5)>=-1e-8 && sign*edge(bx,by,cx,cy,px+.5,py+.5)>=-1e-8 &&
        sign*edge(cx,cy,ax,ay,px+.5,py+.5)>=-1e-8) pixels[py*GRID+px]=1;
    }
  }
  return pixels;
}

function overlappingFootprint(a: Projection, b: Projection) {
  const lo=a.min.map((value,i)=>Math.min(value,b.min[i]));
  const hi=a.max.map((value,i)=>Math.max(value,b.max[i]));
  const left=rasterize(a,lo,hi), right=rasterize(b,lo,hi);
  let aCount=0, bCount=0, intersection=0;
  for (let i=0;i<left.length;i++) {
    aCount+=left[i]; bCount+=right[i]; intersection+=left[i]&right[i];
  }
  return intersection>0 && intersection>=.82*Math.max(aCount,bCount);
}

export function measureWhiteSupportPairs(mesh: Mesh, groups: readonly GeometryPreviewGroup[], joins: readonly Join[]) {
  const byId=new Map(groups.map(group=>[group.id,group.faceIndices]));
  const neighbors=new Map<string,Join[]>();
  for (const join of joins) for (const id of [join.a,join.b]) {
    const edges=neighbors.get(id);
    if (edges) edges.push(join);
    else neighbors.set(id,[join]);
  }
  const summaries=new Map<string,ReturnType<typeof surfaceArea>>();
  const summarize=(id: string, faces: number[])=>{
    const existing=summaries.get(id);
    if (existing) return existing;
    const summary=surfaceArea(mesh,faces);
    summaries.set(id,summary);
    return summary;
  };
  // Joins arrive in descending seam length. Limit repeat projections to two
  // complete mesh scans even when many thin fragments share one large host.
  let remainingHostFaces=2*(mesh.faces.length/3);
  const result: Pair[]=[];
  for (const [id,edges] of neighbors) {
    if (edges.length!==1 || edges[0].edges<3) continue;
    const seam=edges[0], base=seam.a===id ? seam.b : seam.a;
    const faces=byId.get(id), baseFaces=byId.get(base);
    if (!faces?.length || !baseFaces?.length) continue;
    const frame=surfaceFrame(mesh,faces,summarize(id,faces));
    if (!frame) continue;
    const candidate=projection(mesh,faces,frame);
    const span=Math.sqrt(candidate.area), depth=candidate.max[2]-candidate.min[2];
    // Normalize by projected area so that neither mesh units nor triangulation
    // density can turn a narrow contact into a perimeter join.
    if (!(span>0) || depth>.04*span || seam.length<2.5*span) continue;
    // A cap covers a platform at its own scale, not a tiny face of a large body.
    if (baseFaces.length>remainingHostFaces || summarize(base,baseFaces).area>4*candidate.area) continue;
    remainingHostFaces-=baseFaces.length;
    const anchor=projection(mesh,baseFaces,frame);
    const anchorDepth=anchor.max[2]-anchor.min[2];
    const excessOnThinSide=Math.min(candidate.min[2]-anchor.min[2],anchor.max[2]-candidate.max[2]);
    if (anchorDepth<Math.max(2*depth,.02*span) || excessOnThinSide>.02*span) continue;
    if (overlappingFootprint(candidate,anchor)) result.push([id,base]);
  }
  return result;
}
