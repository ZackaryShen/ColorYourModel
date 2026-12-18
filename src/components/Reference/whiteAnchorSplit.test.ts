// @vitest-environment node
import { expect, it, vi } from "vitest";
import { createOpenSCAD } from "openscad-wasm";
import { shoulderClip, type BodyAnchor } from "./whiteBodyAnchor";
import { splitWhiteMesh, type WhiteCut } from "./whiteSplit";
import type { LimbExtensionSegment } from "./whiteLimbTrace";

const { candidates } = vi.hoisted(()=>({candidates:vi.fn()}));
vi.mock("./whiteBodyAnchor", async load=>({
  ...await load<typeof import("./whiteBodyAnchor")>(), anchoredLimbCandidates:candidates,
}));

it("re-cuts an existing sleeve only where its real shoulder cap excludes previously selected faces", async () => {
  const vertices:number[] = [], faces:number[] = [];
  const sides = 12;
  for (let z=0;z<=5;z++) for (let j=0;j<sides;j++) {
    const angle = j*2*Math.PI/sides;
    vertices.push(Math.cos(angle),Math.sin(angle),z);
    if (!z) continue;
    const a=(z-1)*sides+j,b=(z-1)*sides+(j+1)%sides;
    faces.push(a,b,a+sides,b,b+sides,a+sides);
  }
  const ids = Array.from({length:faces.length/3},(_,i)=>i);
  const group = {id:"sleeve",name:"Sewn sleeve and torso",source:null,faceIndices:ids};
  const segment: LimbExtensionSegment = {
    parent:group.id,seedFace:0,faceIndices:Uint32Array.from(ids),
    sections:[0,.3,.6,2.7].map(z=>({center:[0,0,z],axis:[0,0,1],radius:1,reach:1})),
  };
  const anchor: BodyAnchor = {kind:"shoulder",root:"torso",limb:group.id,center:[0,0,2],
    axis:[0,0,-1],radius:1,witnesses:["torso","sleeve"]};
  const clip = shoulderClip(anchor,segment);
  expect(clip).toEqual({center:[0,0,2],axis:[0,0,-1]});
  candidates.mockReturnValue([{parent:group.id,anchor,segment,clip}]);
  const prior = (count: number): WhiteCut => ({
    parent:group.id,limb:{proximal:"arm",distal:"hand"},
    children:[{...group,id:"old sleeve",faceIndices:ids.slice(0,count)},
      {...group,id:"old remainder",faceIndices:ids.slice(count)}],
  });
  const render = vi.fn(async (source:string)=>(await createOpenSCAD({print(){},printErr(){}})).renderToStl(source));
  const cut = (previous: WhiteCut) => splitWhiteMesh({
    mode:"white-split",mesh:{vertices,faces},groups:[group],requested:[group.id],
    anchorPlan:{upper:"torso",tips:[],exclude:[],armTips:["left sleeve",group.id]},anchorContacts:[previous],
  },render);
  const [refined] = await cut(prior(6*sides));
  expect(render.mock.calls[0][0]).toContain("intersection()");
  expect(refined.anchor?.partitionPlane).toEqual(clip);
  expect(refined.children.map(({faceIndices})=>faceIndices)).toEqual([ids.slice(0,4*sides),ids.slice(4*sides)]);
  expect(refined.children.every(child=>child.id.startsWith("sleeve/anchor"))).toBe(true);
  expect(refined.reviewOnly).toBe(true);
  expect(await cut(prior(4*sides))).toEqual([]);
});
