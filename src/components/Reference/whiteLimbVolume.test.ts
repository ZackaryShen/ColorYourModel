// @vitest-environment node
import { expect, it } from "vitest";
import { createOpenSCAD } from "openscad-wasm";
import { Quaternion, Vector3 } from "three";
import { volumeLimbPartition, volumeLimbPlanePartition } from "./whiteLimbVolume";

it("clips a bounded sweep in OpenSCAD coordinates and conserves the indexed surface", async () => {
  const rotation=new Quaternion().setFromAxisAngle(new Vector3(1,2,3).normalize(),1.7);
  const translation=new Vector3(3000,-1700,9100);
  const scale=.16;
  const world=(p:Vector3)=>p.applyQuaternion(rotation).multiplyScalar(scale).add(translation).toArray();
  const vertices:number[]=[], faces:number[]=[];
  const sides=16;
  for (let i=0;i<=5;i++) for (let j=0;j<sides;j++) {
    const a=2*Math.PI*j/sides;
    vertices.push(...world(new Vector3(Math.cos(a),Math.sin(a),i)));
    if (!i) continue;
    const u=(i-1)*sides+j, v=(i-1)*sides+(j+1)%sides;
    faces.push(u,v,u+sides, v,v+sides,u+sides);
  }
  const faceIndices=Array.from({length:faces.length/3},(_,i)=>i);
  const group={id:"parent",name:"parent",source:null,faceIndices};
  const render=async (source:string)=>(await createOpenSCAD({print(){},printErr(){}})).renderToStl(source);
  const segment={
    faceIndices, seedFace:0,
    sections:[0,1,1.7].map(z=>({center:world(new Vector3(0,0,z)),
      axis:new Vector3(0,0,1).applyQuaternion(rotation).toArray(), radius:scale, reach:scale})),
  };
  const cut=await volumeLimbPartition({vertices,faces},group,segment,render);
  expect(cut?.[0]).toEqual(faceIndices.slice(0,4*sides));
  expect(cut?.[1]).toEqual(faceIndices.slice(4*sides));
  const longTrace={...segment,sections:Array.from({length:32},(_,i)=>({
    ...segment.sections[0],center:world(new Vector3(0,0,1.7*i/31)),
  }))};
  expect(await volumeLimbPartition({vertices,faces},group,longTrace,render)).toEqual(cut);
  const axis = new Vector3(0,0,1).applyQuaternion(rotation);
  const bounded = await volumeLimbPartition({vertices,faces},group,{
    ...segment,clip:{center:world(new Vector3(0,0,1)),axis:axis.clone().negate().toArray()},
  },render);
  expect(bounded).toEqual([faceIndices.slice(0,2*sides),faceIndices.slice(2*sides)]);
  const plane = {center:world(new Vector3(0,0,1)),axis:axis.toArray(),seedFace:2*sides};
  expect(await volumeLimbPlanePartition({vertices,faces},group,plane,render))
    .toEqual([faceIndices.slice(2*sides),faceIndices.slice(0,2*sides)]);
  expect(await volumeLimbPlanePartition({vertices,faces},group,{...plane,seedFace:0},render)).toBeUndefined();
  // The uploaded shape alone does not pass. Restrict the rendered STL with
  // geometry that has the same coordinate frame but excludes the seed.
  const excluded=await volumeLimbPartition({vertices,faces},group,segment,
    source=>render(`difference() { ${source} translate([0,0,-1]) cube([4,4,2],center=true); }`));
  expect(excluded).toBeUndefined();
},10000);

it("recovers a complete bounded cuff and rejects another attached surface outside the cap", async () => {
  const sides=16;
  const section=(z:number)=>({center:[0,0,z],axis:[0,0,1],radius:1,reach:1});
  const render=async (source:string)=>(await createOpenSCAD({print(){},printErr(){}})).renderToStl(source);
  async function split(z: number, radius: number, haveGap=true) {
    const vertices:number[]=[], faces:number[]=[];
    for (const [i,k] of [z,0,1,2,6,12].entries()) for (let j=0;j<sides;j++) {
      const a=2*Math.PI*j/sides, r=i===0 ? radius : 1;
      vertices.push(r*Math.cos(a),r*Math.sin(a),k);
      if (!i) continue;
      const u=(i-1)*sides+j, v=(i-1)*sides+(j+1)%sides;
      faces.push(u,v,u+sides,v,v+sides,u+sides);
    }
    const faceIndices=Array.from({length:faces.length/3},(_,i)=>i);
    return volumeLimbPartition({vertices,faces},{id:"parent",name:"parent",source:null,faceIndices},{
      sections:[0,1,2].map(section), seedFace:2*sides, faceIndices:faceIndices.slice(2*sides,6*sides),
      entryGap:haveGap ? {before:section(-.6)} : undefined,
    },render);
  }
  const splitAtCuff=await split(-.6,1.2);
  expect(splitAtCuff?.map(g=>g.length)).toEqual([6*sides,4*sides]);
  expect(await split(-.6,1.2,false)).toBeUndefined();
  expect(await split(-3,1.2)).toBeUndefined();
  expect(await split(-.6,3)).toBeUndefined();
},10000);
