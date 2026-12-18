import { Matrix4, Vector3 } from "three";
import { expect, it } from "vitest";
import { limbHints, skeletonAnchor, skeletonLimb, skeletonPlan, skeletonUncertain } from "./whiteSkeleton";
import { limbJointCollector } from "./whiteLimbJoint";
import { sharedEdges, whiteTopology } from "./whiteTopology";

function tube() {
  const vertices:number[]=[], faces:number[]=[];
  const tags=["other", "lower", "torso", "upper", "near", "tip"];
  const groups=tags.map(tag=>({id:`geometry:0:1000:${tag}`,name:tag,faceIndices:[] as number[],source:null}));
  const [other,lower,torso,upper,near,tip]=groups;
  const count=24, first=-26, last=7;
  for (let x=first;x<=last;x++) for (let j=0;j<count;j++) {
    const theta=2*Math.PI*j/count;
    vertices.push(x,Math.cos(theta)+Math.max(x,0)*.6,Math.sin(theta));
  }
  for (let x=first;x<last;x++) for (let j=0;j<count;j++) {
    const here=(x-first)*count, k=(j+1)%count;
    const owner=x<-21 ? lower : x<-10 ? torso : x<-7 ? upper : x<0 ? near : tip;
    owner.faceIndices.push(faces.length/3,faces.length/3+1);
    faces.push(here+j,here+count+j,here+count+k,here+j,here+count+k,here+k);
  }
  const mesh={vertices,faces};
  const plan={upper:upper.id,lower:lower.id,tips:[tip.id,near.id],exclude:[],uncertain:[] as string[]};
  const scan=()=>whiteTopology({mode:"white-topology",mesh,groups:groups.filter(g=>g.faceIndices.length),skeleton:plan});
  return {mesh,groups,other,torso,upper,lower,near,tip,plan,scan};
}

it("measures the neck and the bend using triangles on both sides, invariant to rigid motion",()=>{
  const {mesh,near,tip,scan}=tube();
  const before=scan().branches?.find(b=>b.target===tip.id)?.joint;
  expect(before).toMatchObject({proximal:near.id,distal:tip.id,root:"upper"});
  expect(before?.radius).toBeCloseTo(1,1);
  expect(before?.bendDegrees).toBeCloseTo(Math.atan(.6)*180/Math.PI,6);
  const transform=new Matrix4().makeRotationAxis(new Vector3(1,2,3).normalize(),1.32).setPosition(5,13,-9);
  const vertex=new Vector3();
  for (let i=0;i<mesh.vertices.length;i+=3) vertex.fromArray(mesh.vertices,i).applyMatrix4(transform).toArray(mesh.vertices,i);
  const after=scan().branches?.find(b=>b.target===tip.id)?.joint;
  expect(after?.bendDegrees).toBeCloseTo(before!.bendDegrees,6);
  expect(after?.radius).toBeCloseTo(before!.radius,6);
  expect(new Vector3().fromArray(after!.center).distanceTo(vertex.fromArray(before!.center).applyMatrix4(transform))).toBeLessThan(1e-6);
  expect(new Vector3().fromArray(after!.axis).distanceTo(vertex.fromArray(before!.axis).transformDirection(transform))).toBeLessThan(1e-6);
  const numbers=new Map([[near.id,1],[tip.id,2]]);
  expect(limbHints(scan().branches!,numbers,[[1],[2]])).toEqual([]);
  expect(limbHints(scan().branches!,numbers,[[1,2]])).toEqual([[1,2,31,1]]);
});

it("retains a local joint but withholds body ownership when links traverse an effect or an anchor is absent",()=>{
  const {upper,plan,scan,tip}=tube();
  plan.uncertain=[upper.id];
  expect(scan().branches?.find(b=>b.target===tip.id)).toMatchObject({joint:{root:undefined},upper:{uncertain:true}});
  plan.uncertain=[];
  plan.lower="";
  expect(scan().branches?.find(b=>b.target===tip.id)).toMatchObject({joint:{root:undefined}});
});

it("rejects disconnected and open junctions",()=>{
  const {mesh,tip,scan}=tube();
  // Relabel one triangle so the boundary is no longer a complete cycle.
  const gap=tip.faceIndices.shift()!;
  expect(scan().branches?.some(b=>b.joint)).toBe(false);
  tip.faceIndices.unshift(gap);
  const copies=new Map<number,number>();
  for (const face of tip.faceIndices) for (let k=3*face;k<3*face+3;k++) {
    const i=mesh.faces[k];
    if (!copies.has(i)) {
      copies.set(i,mesh.vertices.length/3);
      mesh.vertices.push(...mesh.vertices.slice(3*i,3*i+3));
    }
    mesh.faces[k]=copies.get(i)!;
  }
  expect(scan().branches?.some(b=>b.joint)).toBe(false);
});

it("rejects a closed collar whose onward route is supported only by a tiny edge",()=>{
  const {mesh,groups,other,upper,near,tip}=tube();
  // Give an isolated face along the sleeve another limb ID. The hypothesized
  // continuation touches the sleeve, but the entire shared length is tiny.
  const index=upper.faceIndices.findIndex(face=>mesh.faces.slice(3*face,3*face+3)
    .filter(i=>mesh.vertices[3*i]===-7).length===2);
  other.faceIndices.push(...upper.faceIndices.splice(index,1));
  const branches=[
    {target:tip.id,upper:{root:upper.id,distance:40,via:[near.id,other.id]}},
    {target:near.id,upper:{root:upper.id,distance:30,via:[other.id]}},
  ];
  const owners=new Int32Array(mesh.faces.length/3);
  groups.forEach((g,i)=>g.faceIndices.forEach(face=>owners[face]=i));
  const collector=limbJointCollector(mesh,groups,owners,branches)!;
  sharedEdges(mesh.vertices.length/3,mesh.faces.length/3,e=>mesh.faces[e],(i,j,a,b)=>{
    const length=new Vector3().fromArray(mesh.vertices,3*i).distanceTo(new Vector3().fromArray(mesh.vertices,3*j));
    if (owners[a]!==owners[b]) collector.visit(i,j,a,b,length);
  });
  collector.finish();
  expect(branches[0]).not.toHaveProperty("joint");
});

it("treats positional text as a probe and a face as a fallback anchor",()=>{
  expect(skeletonLimb("前腿")).toBe(true);
  expect(skeletonLimb("左前小腿")).toBe(true);
  expect(skeletonLimb("前臂")).toBe(true);
  expect(skeletonLimb("左前臂")).toBe(true);
  expect(skeletonLimb("前侧的前臂")).toBe(true);
  expect(skeletonLimb("right rear forearm")).toBe(true);
  expect(skeletonLimb("前轮")).toBe(false);
  expect(skeletonAnchor("面部")).toBe("upper");
  expect(skeletonAnchor("腰胯部")).toBe("lower");
  expect(skeletonAnchor("头部与上半身腔体")).toBeUndefined();
  expect(skeletonUncertain("脚部支撑")).toBe(true);
  const plan=skeletonPlan(new Map([["a","前腿"],["b","右前腿"],["c","面部"],["d","胸部"],
    ["e","火焰"],["f","右手支撑"]]),[]);
  expect(plan).toMatchObject({upper:"d",tips:["a","b"],uncertain:["e","f"]});
});
