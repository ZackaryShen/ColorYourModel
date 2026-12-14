import { expect, it } from "vitest";
import { matchEvidence, regionBounds, visibleEnd } from "./geometryEvidence";
import type { GeometryClass } from "./geometryClasses";

it("checks the photo point only when the silhouette distinguishes the visible side", () => {
  const silhouette = Uint8Array.from({length: 10000}, (_,i) => +(i % 100 < 40 || i > 8000));
  const numbers = Uint8Array.from(silhouette, (s,i) => s ? (i<5000 ? 1 : 2) : 0);
  const view = { silhouette, numbers, columns: 100 };
  const data = new Uint8ClampedArray(40000);
  const image = { data, width:100, height:100 } as ImageData;
  const group: GeometryClass = { name:"body", numbers:[1], evidence:{ image:1,point:[.2,.2] }, members:[] };
  silhouette.forEach((pixel,i) => data[i*4+3] = pixel*255);
  const check = matchEvidence(view, image)!;
  expect(check(group)).toBe(true);
  expect(check({...group,numbers:[2]})).toBe(false);
  data.fill(255);
  expect(matchEvidence(view, image)).toBeUndefined();
});

it("keeps tolerant naming but requires two distinct aligned masks and consistent material to merge", () => {
  const silhouette = Uint8Array.from({length:10000},(_,i)=>+(i%100<40 || i>8000));
  const numbers = Uint8Array.from(silhouette,(s,i)=>s ? (i<5000?1:2) : 0);
  const data = new Uint8ClampedArray(40000);
  silhouette.forEach((pixel,i)=>data[4*i+3]=pixel*255);
  const check=matchEvidence({columns:100,silhouette,numbers},{width:100,height:100,data} as ImageData)!;
  const a: GeometryClass={members:[],name:"panel",numbers:[1],evidence:{image:1,point:[.2,.49]}};
  const b: GeometryClass={...a,numbers:[2],evidence:{image:1,point:[.2,.6]}};
  expect(check.supportsMerge(a,b)).toBe(true);
  const near={...b,evidence:a.evidence};
  expect(check(near)).toBe(true);
  expect(check.supportsMerge(a,near)).toBe(false);
  expect(check.supportsMerge(a,{...b,evidence:{...b.evidence,image:2}})).toBe(false);
  data.fill(255,20000);
  expect(check.supportsMerge(a,b)).toBe(false);
});

it("reports full extents in the silhouette frame irrespective of blank borders", () => {
  const silhouette = Uint8Array.from([0,0,0,0,0, 0,1,1,1,0, 0,1,1,1,0]);
  const numbers = Uint8Array.from([0,0,0,0,0, 0,2,0,2,0, 0,0,1,0,0]);
  expect(regionBounds({ columns:5, numbers, silhouette })).toEqual([[2,0,0,1000,500],[1,333,500,667,1000]]);
  expect(regionBounds({ columns:5, numbers, silhouette:silhouette.fill(0) })).toEqual([]);
});

it("checks the frontmost triangles from a known end even on a symmetric silhouette", () => {
  const hits = new Int32Array(10000).fill(-1);
  const photo={width:100,height:100,data:new Uint8ClampedArray(40000)} as ImageData;
  for(let y=10;y<90;y++)for(let x=30;x<70;x++){
    const i=y*100+x;
    hits[i]=y<40?12:25;
    photo.data[4*i+3]=255;
  }
  const end = visibleEnd(hits,100,new Map([[1,[12,13]],[2,[25]],[3,[7]]]));
  const group:GeometryClass={name:"panel",numbers:[1],members:[],evidence:{image:1,point:[.5,.25]}};
  expect(matchEvidence(end,photo)).toBeUndefined();
  const verify=matchEvidence(end,photo,true)!;
  expect(verify(group)).toBe(true);
  expect(verify({...group,numbers:[2]})).toBe(false);
  expect(verify({...group,numbers:[3]})).toBe(false);
});
