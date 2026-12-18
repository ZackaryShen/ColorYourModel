import { expect, it } from "vitest";
import { orientJoints, skeletonHints, skeletonPlan, traceSkeleton } from "./whiteSkeleton";
import { whiteTopology } from "./whiteTopology";

function strip() {
  const vertices:number[]=[], faces:number[]=[];
  const groups=Array.from({length:6},(_,i)=>({
    id:"geometry:0:144:"+i, faceIndices:[] as number[], source:null, name:String(i),
  }));
  for (let x=0;x<=24;x++) for (let y=0;y<4;y++) vertices.push(x,y,0);
  for (let x=0;x<24;x++) for (let y=0;y<3;y++) {
    const a=4*x+y, t=faces.length/3;
    groups[Math.floor(x/4)].faceIndices.push(t,t+1);
    faces.push(a,a+4,a+5,a,a+5,a+1);
  }
  const [tip,near,upper,,,lower]=groups.map(g=>g.id);
  const plan={upper,lower,tips:[tip,near],exclude:[] as string[]};
  const mesh={vertices,faces};
  const trace=()=>traceSkeleton(mesh,groups,plan,1);
  return {mesh,groups,tip,near,upper,lower,plan,trace};
}

it("uses a planted tip's indexed paths, not its height or first label",()=>{
  const {mesh,groups,tip,near,upper,lower,plan,trace}=strip();
  const names=new Map([[tip,"鞋"],[near,"前臂"],[upper,"头部"],[lower,"腰部"]]);
  expect(skeletonPlan(names,[])).toEqual(plan);
  names.set(tip,"拳头");
  expect(skeletonPlan(names,[])).toEqual(plan);
  const before=trace();
  expect(before[0]).toEqual({target:tip,upper:{root:upper,distance:8,via:[near]},
    lower:{root:lower,distance:20,via:[near]}});
  for (let i=0;i<mesh.vertices.length;i+=3) {
    mesh.vertices[i+2]=24-mesh.vertices[i];
    mesh.vertices[i]=0;
  }
  expect(trace()).toEqual(before);
  const graph=whiteTopology({mode:"white-topology",mesh,groups,skeleton:plan});
  expect(graph.branches?.[0].upper?.distance).toBe(33);
  expect(graph.joins.some(j=>j.a===tip && j.b===upper)).toBe(false);
});

it("does not use an excluded platform or another assembly as a shortcut",()=>{
  const {groups,near,trace,plan}=strip();
  plan.exclude.push(near);
  expect(trace()).toEqual([]);
  plan.exclude.length=0;
  groups[1].id="geometry:144:168:1";
  expect(trace()).toEqual([]);
});

it("rejects both detached pieces and a single shared vertex",()=>{
  const {mesh,groups,plan,trace}=strip();
  const tip="geometry:0:144:tip";
  plan.tips=[tip];
  const n=mesh.vertices.length/3;
  mesh.vertices.push(-1,0,0, -4,-2,0, -4,2,0, 0,0,0);
  groups.push({id:tip,faceIndices:[144,145],source:null,name:"tip"});
  mesh.faces.push(n+3,n,n+1,n,n+1,n+2);
  expect(trace()).toEqual([]);
  mesh.faces[432]=0;
  expect(trace()).toEqual([]);
});

it("keeps a partial arm path local and never invents the pelvis",()=>{
  const {trace,plan,tip,near,upper}=strip();
  const single=skeletonPlan(new Map([[tip,"fist"],[near,"sleeve"],[upper,"chest"]]),[])!;
  expect(single.lower).toBeUndefined();
  Object.assign(plan,single);
  expect(trace()[0].upper?.via).toEqual([near]);
  expect(skeletonHints(trace(),new Map([[tip,1],[near,2]]),[[1,2]])).toEqual([]);
  expect(skeletonPlan(new Map([[tip,"wheel"],[near,"seat"],[upper,"engine"]]),[])).toBeUndefined();
  expect(skeletonPlan(new Map([[tip,"手"],[near,"袖口"],[upper,"头部"],["other","头部"]]),[])).toBeUndefined();
});

it("orients both detail rows toward the proximal side only with two agreeing paths",()=>{
  const {groups,trace,near,tip}=strip();
  const branches=trace(), ids=new Map([[tip,1],[near,2]]);
  expect(skeletonHints(branches,ids,[[1]])).toEqual([[1,8,20,0,0]]);
  const cut={parent:"arm",joint:{axis:[0,0,1],center:[0,0,0]},children:[groups[1],groups[0]]};
  const oriented=orientJoints([cut],branches)[0];
  expect(oriented.joint).toMatchObject({axis:[-0,-0,-1],proximal:near});
  expect(cut.joint.axis).toEqual([0,0,1]);
  branches[0].lower!.via=[];
  expect(orientJoints([cut],branches)[0]).toBe(cut);
});
