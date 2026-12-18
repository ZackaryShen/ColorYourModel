import { expect, it, vi } from "vitest";
import { analyzeWhiteMesh } from "./whiteAnalysis";
import type { WhiteView } from "./whiteAtlas";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import type { WhiteCut } from "./whiteSplit";

vi.mock("./whiteAtlas", () => ({
  whiteAtlas(_views: WhiteView[], groups: Group[], _faces: number, numbers = new Map()) {
    for (const group of groups) if (!numbers.has(group.id)) numbers.set(group.id,numbers.size+1);
    return {images:["overview"],visible:[[...groups.map(g=>numbers.get(g.id))]],numbers,joints:[]};
  },
  detailAtlas(_views: WhiteView[], groups: Group[], numbers: Map<string,number>) {
    return {images:["detail"],visible:[groups.map(g=>numbers.get(g.id))]};
  },
}));

const group = (id: string, ...faceIndices: number[]) => ({id,name:id,faceIndices,source:null});
const groups = [group("prop",0,1),group("chest",2),group("hip",3),group("left",4),group("right",5,6)];
const oldCut: WhiteCut = {parent:"prop",children:[group("tip",0),group("end",1)]};
const ankleCut: WhiteCut = {parent:"right",children:[group("shoe",5),group("shin",6)],reviewOnly:true,
  anchor:{kind:"hip",root:"hip",limb:"right",center:[1,0,1],axis:[0,0,-1],radius:1,witnesses:["hip","right"],
    partitionPlane:{center:[0,0,0],axis:[0,0,-1]}}};
const answers = [
  {parts:[[1,"brace"],[2,"chest"],[3,"waist"],[4,"leg"],[5,"shoe"]],split:[]},
  {parts:[[2,"chest"],[3,"waist"],[4,"leg"],[5,"foot"],[6,"left end"],[7,"right end"]],split:[]},
  {parts:[[5,"shoe"],[6,"left end"],[7,"right end"]],split:[]},
];

function fixture(observations = answers) {
  const inspect = vi.fn<Parameters<typeof analyzeWhiteMesh>[2]["inspect"]>();
  for (const answer of observations) inspect.mockResolvedValueOnce(answer);
  return {
    current:vi.fn(()=>true),status:vi.fn(),reviewReady:vi.fn(),
    capture:()=>[{restore:vi.fn()} as unknown as WhiteView],
    topology:async (regions: Group[])=>({
      bounds:Object.fromEntries(regions.map(g=>[g.id,[0,0,0,100,100,100]])),joins:[],
    }),
    cut:vi.fn<Parameters<typeof analyzeWhiteMesh>[2]["cut"]>().mockResolvedValueOnce([oldCut]),
    inspect,
  };
}

it("adds an opt-in anchor cut after the unchanged visual review and keeps its children local", async () => {
  const io = fixture();
  io.cut.mockResolvedValueOnce([ankleCut]);
  const result = await analyzeWhiteMesh(groups,7,io);
  expect(io.inspect.mock.calls.map(([atlas,detail])=>[atlas.images,atlas.visible,detail])).toEqual([
    [["overview"],[[1,2,3,4,5]],false],
    [["overview"],[[6,7,2,3,4,5]],false],
    [["detail"],[[6,7,5]],true],
  ]);
  expect(io.cut.mock.calls[1].slice(1)).toEqual([
    ["chest","hip","left","right"],[],[],
    expect.objectContaining({legTips:expect.arrayContaining(["left","right"])}),[oldCut],
  ]);
  expect(io.reviewReady).toHaveBeenCalledWith(expect.objectContaining({cuts:[oldCut],calls:3}));
  expect(result?.cuts).toEqual([oldCut,ankleCut]);
  expect(result?.names.get("shoe")).toEqual({number:8,choices:[]});
  expect(result?.names.get("shin")).toEqual({number:9,choices:[]});
});

it("starts a local anchor search from two supported limbs and the shared torso when the initial plan is absent", async () => {
  const observations = answers.map(answer=>({...answer,parts:answer.parts.map(([id,name])=>
    [id,id===2 ? "torso" : id===3 ? "cloth" : name])}));
  const io = fixture(observations);
  io.cut.mockResolvedValueOnce([ankleCut]);
  const result = await analyzeWhiteMesh(groups,7,io);
  expect(io.inspect).toHaveBeenCalledTimes(3);
  expect(io.cut.mock.calls[1][4]).toMatchObject({
    upper:undefined,lower:undefined,trunkCandidates:["chest"],legTips:["left","right"],
  });
  expect(result?.cuts).toEqual([oldCut,ankleCut]);

  const machine = fixture(observations.map(answer=>({...answer,parts:answer.parts.map(([id,name])=>
    [id,id===2 ? "fairing" : id===4 || id===5 ? "control arm" : name])})));
  await analyzeWhiteMesh(groups,7,machine);
  expect(machine.cut).toHaveBeenCalledTimes(1);
  expect(machine.reviewReady).not.toHaveBeenCalled();
});

it("keeps the completed review when the optional anchor worker fails or is cancelled", async () => {
  const failed = fixture();
  failed.cut.mockRejectedValueOnce(new Error("OpenSCAD unavailable"));
  const review = await analyzeWhiteMesh(groups,7,failed);
  expect(review).toBe(failed.reviewReady.mock.calls[0][0]);
  expect(review?.cuts).toEqual([oldCut]);

  const cancelled = fixture();
  cancelled.cut.mockImplementationOnce(async () => {
    cancelled.current.mockReturnValue(false);
    return [ankleCut];
  });
  await expect(analyzeWhiteMesh(groups,7,cancelled)).rejects.toMatchObject({name:"AbortError"});
  expect(cancelled.reviewReady).toHaveBeenCalledWith(expect.objectContaining({cuts:[oldCut],calls:3}));
});
