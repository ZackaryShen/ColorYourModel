import { expect, it } from "vitest";
import { Vector3 } from "three";
import { readNames, reconcile } from "./whiteReview";
import { connectedJoint } from "./whiteJoint";
import { contactHints } from "./whiteAnalysis";
import { supportSections } from "./whiteContacts";
import { jointViews, type WhiteView } from "./whiteAtlas";

function view(direction:number[], a:number,b:number) {
  return { direction:new Vector3(...direction).normalize(), ids:new Int32Array(a+b).fill(1,a) } as WhiteView;
}

it("prefers views exposing both regions and avoids axial, rolled and occluded duplicates",()=>{
  const front=view([1,0,0],100,200);
  const side=view([0,1,0],80,80);
  const axial=view([0,0,1],1000,1000);
  const reverse=view([-1,0,0],120,120);
  const hidden=view([0,-1,0],0,1000);
  const mask=new Uint8Array([1,2]);
  const joint={center:[0,0,0],axis:[0,0,-1]};
  expect(jointViews([front,side,axial,reverse,hidden],mask,joint)).toEqual([front,side]);
  expect(jointViews([axial,hidden],mask,joint)).toEqual([]);
});

it("repairs only a minor island attached across the plane and rejects a loose surface",()=>{
  const vertices=[0,0,0, 1,0,0, 2,0,0, 0,1,0, 1,1,0, 2,1,0, 0,2,0, 1,2,0, 2,2,0, .5,2.01,0];
  const faces=[0,1,3,1,4,3,1,2,4,2,5,4, 3,4,6,4,7,6,4,5,7,5,8,7, 6,7,9];
  const cut=()=>connectedJoint({vertices,faces},[[0,1,2,3,8],[4,5,6,7]]);
  expect(cut()?.regions).toEqual([[0,1,2,3],[8,4,5,6,7]]);
  expect(cut()?.joint.center).toEqual([1,1,0]);
  vertices[28]=3;
  expect(cut()).toBeUndefined();
  vertices[28]=2.01;
  faces[24]=8;
  expect(cut()).toBeUndefined();
});

function platform() {
  const vertices:number[]=[],faces:number[]=[];
  function quad(a:number,b:number,c:number,d:number) {faces.push(a,b,c,a,c,d);}
  vertices.push(0,0,0, 0,0,5, 100,0,5, 100,100,5, 0,100,5);
  quad(1,2,3,4);
  function column(x:number,y:number,r:number,z:number) {
    const start=vertices.length/3;
    for (const h of [z,100]) vertices.push(x,y,h, x+r,y,h, x+r,y+r,h, x,y+r,h);
    for (let i=0;i<4;i++) {
      const a=start+i,b=start+(i+1)%4;
      quad(a,b,b+4,a+4);
    }
  }
  column(10,50,18,5);
  column(70,50,18,5);
  column(45,10,7,5);
  return {vertices,faces};
}

it("measures separate support sections without assigning anatomy, including a rotated print",()=>{
  const mesh=platform();
  const groups=[[],Array.from({length:8},(_,i)=>18+i)];
  const support=supportSections(mesh,groups,[0,0,1])!;
  expect(support.end).toBe(1);
  expect(support.boxes.map(b=>b[0])).toEqual([0,0,1]);
  expect(support.boxes[2].slice(3)).toEqual([7,7]);
  expect(support.witnesses).toHaveLength(3);
  for (const [index, samples] of support.witnesses!.entries()) {
    const allowed = Array.from({length:8},(_,i)=>2+index*8+i);
    expect(samples).toHaveLength(2);
    for (const sample of samples) {
      expect(sample.every(([face, length])=>allowed.includes(face) && length>0)).toBe(true);
      expect(sample.reduce((sum,[,length])=>sum+length,0)).toBeCloseTo((index===2 ? 7 : 18)*4*2.55);
    }
  }
  const rotated=mesh.vertices.map((_,i)=>{
    const k=i-i%3;
    return [100-mesh.vertices[k+2],mesh.vertices[k],mesh.vertices[k+1]][i%3];
  });
  expect(support.normal).toEqual([0,0,1]);
  expect(supportSections({...mesh,vertices:rotated},groups,[-1,0,0])).toEqual({...support,normal:[-1,0,0]});
  const children=["a","b"].map(id=>({id,name:id,source:null,faceIndices:[]}));
  const cut={parent:"ab",children,joint:{axis:[0,0,1],center:[0,0,0],support}};
  const ids=new Map([["a",11],["b",23]]);
  expect(contactHints([cut],ids,[[23]])).toEqual([]);
  const transmitted = contactHints([cut],ids,[[11,23]]);
  expect(transmitted[2][0]).toBe(23);
  expect(transmitted.map(row=>row.length)).toEqual([5,5,5]);
});

it("withholds evidence without a deck or if the target is suspended or the axis is oblique",()=>{
  const mesh=platform();
  const groups=[[],Array.from({length:8},(_,i)=>18+i)];
  expect(supportSections(mesh,groups,[.6,0,.8])).toBeUndefined();
  for (let i=21;i<25;i++) mesh.vertices[3*i+2]=15;
  expect(supportSections(mesh,groups,[0,0,1])).toBeUndefined();
  mesh.faces.splice(0,6);
  expect(supportSections(mesh,[[],[0,1]],[0,0,1])).toBeUndefined();
});

it("blocks accidental agreement on half of a conflicting arm/leg chain",()=>{
  const ids=new Map([["a",25],["b",28]]);
  const pair=(a:string,b:string)=>readNames({parts:[[25,a],[28,b]],split:[]},[[25,28]],ids);
  const children=["a","b"].map(id=>({id,name:id,source:null,faceIndices:[]}));
  const cuts=[{parent:"ab",children}];
  const mixed=reconcile(ids,[pair("小腿","鞋"),pair("小腿","握拳的手")],cuts);
  expect(mixed.get("a")?.poseConflict).toBe(true);
  expect(mixed.get("a")?.suggested).toBeUndefined();
  expect(mixed.get("b")?.choices).toEqual(["鞋","握拳的手"]);
  const arm=pair("forearm","fist");
  expect(reconcile(ids,[arm,arm],cuts).get("b")?.suggested).toBe("fist");
  expect(reconcile(ids,[arm,pair("calf","fist")],cuts).get("b")?.suggested).toBeUndefined();
});
