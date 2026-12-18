// @vitest-environment node
import { expect, it, vi } from "vitest";
import { Quaternion, Vector3 } from "three";
import { createOpenSCAD } from "openscad-wasm";
import { splitWhiteMesh, type SplitJob } from "./whiteSplit";

// Independently labelled flared cuff with two panels sharing indexed edges.
function fixture(flare=1.5, depth=3, tilt=0, scale=1) {
  const vertices:number[]=[], faces:number[]=[], shoe:number[]=[], leg:number[]=[];
  const groups=["mixed","inner","outer"].map(id=>({id,name:id,source:null,faceIndices:[] as number[]}));
  const rotation=new Quaternion().setFromAxisAngle(new Vector3(2,3,-1).normalize(),tilt);
  const n=32;
  const profile=[[1+flare,-depth],[1+flare,-Math.min(depth/2,1)],[1,0],[1,2],[1,4],[1,7]];
  for (const [i,[r,z]] of profile.entries()) for (let j=0;j<n;j++) {
    const t=2*Math.PI*j/n;
    const v=new Vector3(r*Math.cos(t),r*Math.sin(t),z).multiplyScalar(scale).applyQuaternion(rotation);
    vertices.push(...v.add(new Vector3(13,-2,6)).toArray());
    if (!i) continue;
    const a=(i-1)*n+j,b=(i-1)*n+(j+1)%n;
    const indices=[faces.length/3,faces.length/3+1];
    faces.push(a,b,a+n,b,b+n,a+n);
    const panel=i>=4 && j%16<6 ? (j<16 ? 1 : 2) : 0;
    groups[panel].faceIndices.push(...indices);
    if (!panel) (i<=2 ? shoe : leg).push(...indices);
  }
  const job:SplitJob={mode:"white-split",mesh:{vertices,faces},groups,requested:["mixed"],
    cuffPlan:{parent:"mixed",panels:["inner","outer"]}};
  return {job,shoe,leg};
}

const render=async (source:string)=>(await createOpenSCAD({print(){},printErr(){}})).renderToStl(source);

it("preserves both original face sets across rotation, scale and reversed face order",async ()=>{
  for (const [tilt,scale] of [[0,1],[2.8,.1],[-1.4,10]]) {
    const {job,shoe,leg}=fixture(1.5,3,tilt,scale);
    if (tilt) job.groups[0].faceIndices.reverse();
    const [cut]=await splitWhiteMesh(job,render);
    expect(cut?.reviewOnly).toBe(true);
    expect(cut?.shoe?.panels).toEqual(["inner","outer"]);
    expect(cut.children.map(g=>g.faceIndices.slice().sort((a,b)=>a-b))).toEqual([shoe,leg]);
  }
},10000);

it("abstains for a smooth continuation, shallow sole, or unsupported panel hypothesis",async ()=>{
  const never=vi.fn(render);
  const {job}=fixture();
  for (const trial of [fixture(0).job, fixture(1.5,.2).job, {...job,requested:[]},
    {...job,cuffPlan:{parent:"mixed",panels:["inner","inner"]}}]) {
    expect(await splitWhiteMesh(trial,never)).toEqual([]);
  }
  // Coincident vertices on the second panel cannot replace shared indices.
  const v=job.mesh.vertices as number[], f=job.mesh.faces as number[];
  const offset=v.length/3;
  v.push(...v);
  for (const face of job.groups[2].faceIndices) for (let k=0;k<3;k++) f[3*face+k]+=offset;
  expect(await splitWhiteMesh(job,never)).toEqual([]);
  expect(never).not.toHaveBeenCalled();
});

it("rejects disagreement with the rendered constraint outside the local cuff band",async ()=>{
  const altered=vi.fn((source:string)=>render(`translate([0,0,0.6]) { ${source} }`));
  expect(await splitWhiteMesh(fixture().job,altered)).toEqual([]);
  expect(altered).toHaveBeenCalledOnce();
});

it("closes a short panel gap for measurement only and rejects an open side",async ()=>{
  for (const count of [1,10]) {
    const {job,shoe,leg}=fixture();
    // The first upper strip belongs to a different CYM patch at the opening.
    const gap=leg.splice(0,count*2);
    job.groups[0].faceIndices=shoe.concat(leg);
    job.groups.push({id:"extra",name:"extra",source:null,faceIndices:gap});
    const result=await splitWhiteMesh(job,render);
    if (count===1) expect(result[0]?.children.map(c=>c.faceIndices)).toEqual([shoe,leg]);
    else expect(result).toEqual([]);
  }
});

it("does not attach a detached triangle on the shoe side even if its area is negligible",async ()=>{
  const {job}=fixture();
  const v=job.mesh.vertices as number[], f=job.mesh.faces as number[];
  const i=v.length/3;
  job.groups[0].faceIndices.push(f.length/3);
  v.push(0,0,-5,.01,0,-5,0,.01,-5);
  f.push(i,i+1,i+2);
  const never=vi.fn(render);
  expect(await splitWhiteMesh(job,never)).toEqual([]);
  expect(never).not.toHaveBeenCalled();
});

// A flared hand and a short sleeve share one closed wrist crease.
// The final ring represents a separate CYM sleeve, not a second witness.
function wristFixture(angle=0,scale=1) {
  const vertices:number[]=[],faces:number[]=[],hand:number[]=[],cuff:number[]=[],sleeve:number[]=[];
  const q=new Quaternion().setFromAxisAngle(new Vector3(-1,3,2).normalize(),angle);
  const rings=[[5,-6],[1,0],[2.5,2],[2.5,3],[2.5,4]];
  const n=32;
  for (const [i,[r,z]] of rings.entries()) for(let j=0;j<n;j++) {
    const a=j*2*Math.PI/n;
    const p=new Vector3(r*Math.cos(a),r*Math.sin(a),z).applyQuaternion(q).multiplyScalar(scale);
    vertices.push(...p.toArray());
    if (!i) continue;
    const u=(i-1)*n+j,v=(i-1)*n+(j+1)%n;
    (i===1 ? hand : i===4 ? sleeve : cuff).push(faces.length/3,faces.length/3+1);
    faces.push(u,v,u+n,v,v+n,u+n);
  }
  const job:SplitJob={mode:"white-split",mesh:{vertices,faces},requested:["mixed"],
    groups:[{id:"mixed",name:"",source:null,faceIndices:[...hand,...cuff]},
      {id:"sleeve",name:"",source:null,faceIndices:sleeve}],
    cuffPlan:{kind:"wrist",parent:"mixed",panels:["sleeve"]}};
  return {job,hand,cuff};
}

it("keeps wrist cuts opt-in and checks both original face sets in a rotated frame",async ()=>{
  for (const [tilt,scale] of [[0,1],[1.7,.1],[-2,10]]) {
    const {job,hand,cuff}=wristFixture(tilt,scale);
    if (tilt) job.groups[0].faceIndices.reverse();
    const [cut]=await splitWhiteMesh(job,render);
    expect(cut?.reviewOnly).toBe(true);
    expect(cut?.wrist?.panels).toEqual(["sleeve"]);
    expect(cut?.shoe).toBeUndefined();
    expect(cut.children.map(g=>g.faceIndices.slice().sort((a,b)=>a-b))).toEqual([hand,cuff]);
  }
});

it("rejects incomplete wrist rings, missing sleeve contact and shifted constraint volumes",async ()=>{
  const {job}=wristFixture();
  const open=wristFixture().job;
  open.groups[0].faceIndices.splice(0,2);
  const never=vi.fn(render);
  expect(await splitWhiteMesh(open,never)).toEqual([]);
  expect(await splitWhiteMesh({...job,groups:job.groups.slice(0,1)},never)).toEqual([]);
  expect(never).not.toHaveBeenCalled();
  const shifted=vi.fn((source:string)=>render(`translate([0,0,0.6]) { ${source} }`));
  expect(await splitWhiteMesh(job,shifted)).toEqual([]);
  expect(shifted).toHaveBeenCalledOnce();
});
