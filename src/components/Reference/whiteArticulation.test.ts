import { describe, expect, it } from "vitest";
import { Vector3 } from "three";
import { measureArticulationContact, measureArticulationDecks, measureArticulationHeldObject,
  measureWhiteArticulation } from "./whiteArticulation";
import type { BodyAnchor } from "./whiteBodyAnchor";
import type { Branch } from "./whiteSkeleton";

const id=(name:string)=>"geometry:0:test:"+name;
const jointRadius=Math.sqrt(12/Math.PI);

function model({bottom=.1, withDeck=true, rod=false, detached=false, bent=false}={}) {
  const vertices:number[]=[], faces:number[]=[], groups:{id:string;name:string;source:null;faceIndices:number[]}[]=[];
  const group=(name:string)=>{
    const g={id:id(name),name,source:null,faceIndices:[] as number[]};
    groups.push(g);
    return g;
  };
  const base=(p:number[])=>{const i=vertices.length/3;vertices.push(...p);return i;};
  function ring(z:number,radius=2,x=0) {
    const start=vertices.length/3;
    for(let i=0;i<12;i++) {
      const angle=2*Math.PI*i/12;
      vertices.push(x+radius*Math.cos(angle),radius*Math.sin(angle),z);
    }
    return start;
  }
  function walls(a:number,b:number,g:ReturnType<typeof group>) {
    for(let i=0;i<12;i++) {
      const j=(i+1)%12;
      g.faceIndices.push(faces.length/3,faces.length/3+1);
      faces.push(a+i,a+j,b+j,a+i,b+j,b+i);
    }
  }
  const distal=group("end"), proximal=group("shaft"), deck=group("base");
  const height=bottom+5.6;
  const lowest=ring(bottom,2,bent ? 3.5 : 0);
  const middle=ring(bottom+2.7,2,bent ? 1.8 : 0);
  const seam=ring(height);
  walls(lowest,middle,distal);walls(middle,seam,distal);
  walls(detached ? ring(height) : seam,ring(height+7),proximal);
  if (rod) {
    const object=group("rod"), tip=ring(bottom-29,.7), shaft=ring(bottom-4,.8);
    walls(tip,shaft,object); walls(shaft,lowest,object);
  }
  if (withDeck) for (const z of [0,-4]) {
    const a=base([-14,-14,z]), b=base([14,-14,z]),c=base([14,14,z]),d=base([-14,14,z]);
    deck.faceIndices.push(faces.length/3,faces.length/3+1);
    faces.push(a,b,c,a,c,d);
  }
  const roots={upper:id("torso"), tips:[proximal.id,distal.id],exclude:[deck.id]};
  const anchors:BodyAnchor[]=[{kind:bent ? "hip" : "shoulder",root:id("torso"),limb:proximal.id,
    center:[0,0,height+8],axis:[0,0,-1],radius:jointRadius,witnesses:[proximal.id]}];
  const branches:Branch[]=[{target:distal.id,joint:{proximal:proximal.id,distal:distal.id,
    center:[0,0,height],axis:[bent ? .25 : 0,0,-1],radius:jointRadius,bendDegrees:bent ? 34 : 0}}];
  return {mesh:{vertices,faces},groups,branches,anchors,plan:roots,distal};
}

describe("articulation from original white-mesh regions",()=>{
  it("finds a wrist on two original manifold regions without a cut or a standing pose",()=>{
    const job=model({bottom:6});
    const [arm]=measureWhiteArticulation(job);
    expect(arm).toMatchObject({family:"arm",terminal:"hand-like",summary:"wrist",
      contact:{state:"clearance",site:"terminal",reference:id("base")}});
    expect(arm.contact.distance).toBeCloseTo(6);
    expect(arm.sections.proximal).toBeGreaterThanOrEqual(2);
    expect(arm.sections.distal).toBeGreaterThanOrEqual(2);
    const withoutAnchor=measureWhiteArticulation({...job,anchors:[]});
    expect(withoutAnchor[0].family).toBe("unknown");
    expect(withoutAnchor[0].terminal).toBe("unknown");
  });

  it("distinguishes support, physical clearance, no observed plane, and penetration of the top plane",()=>{
    const anchor=new Vector3(0,0,10);
    const job=model();
    const decks=measureArticulationDecks(job);
    const at=(z:number,x=0)=>measureArticulationContact({mesh:job.mesh,decks,anchor,
      points:[new Vector3(x,0,z)],radius:2,site:"joint"});
    expect(at(.1)).toMatchObject({state:"supported",site:"joint",reference:id("base")});
    expect(at(.1).distance).toBeCloseTo(.1);
    expect(at(2).state).toBe("clearance");
    expect(at(2).distance).toBeCloseTo(2);
    expect(at(-1)).toEqual({state:"unknown",site:"joint"});
    expect(at(.1,40)).toEqual({state:"unknown",site:"joint"});
    const noDeck=measureWhiteArticulation(model({bottom:6,withDeck:false}));
    expect(noDeck[0].contact).toEqual({state:"unknown",site:"terminal"});
  });

  it("measures a bend without a second limb or requiring ground contact",()=>{
    const [leg]=measureWhiteArticulation(model({bottom:6,bent:true}));
    expect(leg).toMatchObject({family:"leg",terminal:"foot-like",summary:"ankle",
      contact:{state:"clearance"}});
    expect(leg.joint.bendDegrees).toBeGreaterThan(20);
    expect(leg.jointContact.state).toBe("clearance");
  });

  it("preserves contact geometry when the entire mesh and support plane rotate",()=>{
    const job=model({bottom:6,bent:true});
    const [original]=measureWhiteArticulation(job);
    const rotate=([x,y,z]:readonly number[]):[number,number,number]=>[x,-z,y];
    const vertices:number[]=[];
    for(let i=0;i<job.mesh.vertices.length;i+=3) vertices.push(...rotate(job.mesh.vertices.slice(i,i+3)));
    const branches=job.branches.map(branch=>({...branch,joint:{...branch.joint!,
      center:rotate(branch.joint!.center),axis:rotate(branch.joint!.axis),
    }}));
    const anchors=job.anchors.map(anchor=>({...anchor,center:rotate(anchor.center),axis:rotate(anchor.axis)}));
    const [rotated]=measureWhiteArticulation({...job,mesh:{...job.mesh,vertices},branches,anchors});
    expect(rotated.contact.state).toBe(original.contact.state);
    expect(rotated.contact.distance).toBeCloseTo(original.contact.distance!);
    expect(rotated.joint.bendDegrees).toBeCloseTo(original.joint.bendDegrees);
  });

  it("distinguishes an adjacent held rod from an anatomical group and the excluded base",()=>{
    const job=model({bottom:8,rod:true});
    const rod=measureArticulationHeldObject(job,job.distal,2);
    expect(rod).toMatchObject({id:id("rod"),kind:"elongated-held-object"});
    expect(measureArticulationHeldObject(job,job.distal,2,new Set([id("rod")]))).toBeUndefined();
    expect(measureArticulationHeldObject({...job,plan:{...job.plan,exclude:[id("rod"),id("base")]}},
      job.distal,2)).toBeUndefined();
  });

  it("does not attach a limb from coincidences between separately indexed parts",()=>{
    expect(measureWhiteArticulation(model({detached:true}))).toEqual([]);
  });
});
