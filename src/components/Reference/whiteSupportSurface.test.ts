import { Euler, Vector3 } from "three";
import { expect, it } from "vitest";
import { whiteTopology, type Topology } from "./whiteTopology";
import { measureWhiteSupportPairs, whiteSupportSurfaces } from "./whiteSupportSurface";
import type { Names } from "./whiteReview";

const group = (id: string, faceIndices: number[]) => ({id,name:id,faceIndices,source:null});

function platform(splitSide = false) {
  const vertices=new Float32Array([0,0,0, 80,0,0, 80,74,0, 0,74,0,
    0,0,8, 80,0,8, 80,74,8, 0,74,8]);
  const faces=new Uint32Array([0,2,1, 0,3,2, 4,5,6, 4,6,7,
    0,1,5, 0,5,4, 1,2,6, 1,6,5, 2,3,7, 2,7,6, 3,0,4, 3,4,7]);
  const groups=[group("surface",[0,1]),group("base",[2,3,4,5,6,7,8,9,...(splitSide ? [] : [10,11])])];
  if (splitSide) groups.push(group("contact",[10,11]));
  return {mode:"white-topology" as const,mesh:{vertices,faces},groups};
}

it("finds the broad thin platform face after arbitrary rotation, translation and scaling",()=>{
  const job=platform();
  expect(whiteTopology(job).supportPairs).toEqual([["surface","base"]]);
  const {vertices}=job.mesh;
  const rotation=new Euler(.61,2.44,-.33);
  const p=new Vector3();
  for (let i=0;i<vertices.length;i+=3) {
    p.fromArray(vertices,i).applyEuler(rotation).multiplyScalar(2.8).addScalar(410).toArray(vertices,i);
  }
  expect(whiteTopology(job).supportPairs).toEqual([["surface","base"]]);
});

it("withholds a face that shares indexed edges with two regions",()=>{
  expect(whiteTopology(platform(true)).supportPairs).toBeUndefined();
});

it("requires projected triangle coverage in addition to a long shared line",()=>{
  const job=platform();
  job.groups[1]=group("base",[4,5,6,7,8,9,10,11]); // Open vertical walls project only to the outline.
  expect(whiteTopology(job).supportPairs).toBeUndefined();
  const joins=[{a:"surface",b:"base",edges:4,length:20,angle:0,sharp:0}];
  expect(measureWhiteSupportPairs(job.mesh,platform().groups,joins)).toEqual([]);
});

function observation(surface: string, base: string, split = new Set<string>()): Names {
  return {names:new Map([["surface",surface],["base",base]]),roll:0,merges:[],split};
}

it.each(["底座上缘","底座侧沿","底座侧缘","base rim","base side","base side edge"])(
  "accepts one explicit bottom vote and two base votes including %s",baseLabel=>{
  const graph: Topology = {bounds:{},joins:[],supportPairs:[["surface","base"]]};
  const rows=new Map([["surface",{number:23,choices:["底座底面"]}],["base",{number:1,choices:[baseLabel,"底座"]}]]);
  const first=observation("底座底面",baseLabel);
  const second=observation("","底座");
  expect(whiteSupportSurfaces(graph,[first,second],rows,[])).toEqual(new Set(["surface"]));
  expect(whiteSupportSurfaces(graph,[first],rows,[])).toEqual(new Set());
});

it("does not relabel anatomical or mechanical surfaces, conflicted rows or a proposed cut",()=>{
  const graph: Topology = {bounds:{},joins:[],supportPairs:[["surface","base"]]};
  const rows=new Map([["surface",{number:23,choices:["底座底面"]}],["base",{number:1,choices:["底座"]}]]);
  const first=observation("底座底面","底座");
  const noBase=observation("鞋","座垫");
  const second=observation("","底座");
  const split=observation("","底座",new Set(["surface"]));
  const cuts=[{parent:"unconfirmed",children:[group("surface",[0]),group("another",[1])]}];
  expect(whiteSupportSurfaces(graph,[first,noBase],rows,[])).toEqual(new Set());
  expect(whiteSupportSurfaces(graph,[first,split],rows,[])).toEqual(new Set());
  expect(whiteSupportSurfaces(graph,[first,second],rows,cuts)).toEqual(new Set());
  rows.set("surface",{number:23,choices:["底座底面","靴子"]});
  expect(whiteSupportSurfaces(graph,[first,second],rows,[])).toEqual(new Set());
});
