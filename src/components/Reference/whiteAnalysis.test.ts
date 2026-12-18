import { expect, it, vi } from "vitest";
import { analyzeWhiteMesh } from "./whiteAnalysis";
import type { WhiteView } from "./whiteAtlas";
import type { GeometryPreviewGroup as Group } from "./geometryPreview";
import type { WhiteCut } from "./whiteSplit";
import type { ReverseLimbEvidence } from "./whiteReverseEvidence";
import type { WhiteArticulationEvidence } from "./whiteArticulation";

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

it("can retry one unchanged OpenSCAD split with the measured hips and never edits the published preview", async () => {
  const observed = answers.map((answer,i)=>i===0 ? answer : {...answer,parts:answer.parts.map(([id,name])=>
    [id,id===6 ? "calf" : id===7 ? "shoe" : id===5 && i===1 ? "flame" : name])});
  const io = fixture(observed);
  const measuredCut: WhiteCut = {...oldCut,joint:{center:[0,0,0],axis:[0,0,1],support:{
    end:1,boxes:[[0,0,0,1,1],[0,2,2,1,1],[1,4,4,1,1]],
    witnesses:[[[[1,1]],[[2,1]]],[[[3,1]],[[4,1]]],[[[5,1]],[[6,1]]]],
  }}};
  io.cut.mockReset().mockResolvedValueOnce([measuredCut]).mockResolvedValueOnce([]).mockResolvedValueOnce([ankleCut]);
  const hips: ReverseLimbEvidence["hips"] = ["left","right"].map((limb,i)=>({
    kind:"hip",center:[i,0,2],axis:[0,0,-1],radius:1,root:"hip",limb,witnesses:["hip",limb],
    distalGuide:{center:[i,0,1],axis:[0,0,-1],radius:1},
  })) as ReverseLimbEvidence["hips"];
  const reverseEvidence: ReverseLimbEvidence[] = [{proximal:"tip",distal:"end",members:["tip","end"],hips,
    legSupports:[{members:["left"],center:[0,0,0]},{members:["right"],center:[1,0,0]}],
    extraContact:{member:"end",center:[2,0,0]}}];
  const measureReverse = vi.fn<NonNullable<Parameters<typeof analyzeWhiteMesh>[2]["measureReverse"]>>()
    .mockResolvedValue(reverseEvidence);
  const result = await analyzeWhiteMesh(groups,7,{...io,measureReverse});
  expect(io.inspect).toHaveBeenCalledTimes(3);
  expect(measureReverse.mock.calls[0][2]).toMatchObject({
    legHints:expect.arrayContaining(["left","right"]),uncertain:expect.arrayContaining(["right"]),
  });
  expect(io.cut).toHaveBeenCalledTimes(3);
  expect(io.cut.mock.calls[2][4]?.verifiedHips).toEqual(hips);
  expect(result?.cuts).toEqual([measuredCut,ankleCut]);
  expect(result?.names.get("tip")).toMatchObject({choices:["calf"],reverseEvidence:reverseEvidence[0]});
  expect(result?.names.get("tip")?.suggested).toBeUndefined();
  expect(io.reviewReady.mock.calls[0][0].names.get("tip").suggested).toBe("calf");
  expect(io.reviewReady.mock.calls[0][0].names.get("tip").reverseEvidence).toBeUndefined();

  const firstSucceeds = fixture(observed);
  firstSucceeds.cut.mockReset().mockResolvedValueOnce([measuredCut]).mockResolvedValueOnce([ankleCut]);
  await analyzeWhiteMesh(groups,7,{...firstSucceeds,measureReverse});
  expect(firstSucceeds.cut).toHaveBeenCalledTimes(2);
  expect(measureReverse).toHaveBeenCalledTimes(2);

  const noContacts = fixture(observed);
  noContacts.cut.mockResolvedValueOnce([]);
  await analyzeWhiteMesh(groups,7,{...noContacts,measureReverse});
  expect(measureReverse).toHaveBeenCalledTimes(2);

  const cancelled = fixture(observed);
  cancelled.cut.mockReset().mockResolvedValueOnce([measuredCut]).mockResolvedValueOnce([]);
  await expect(analyzeWhiteMesh(groups,7,{
    ...cancelled,
    measureReverse:async () => {
      cancelled.current.mockReturnValue(false);
      return reverseEvidence;
    },
  })).rejects.toMatchObject({name:"AbortError"});
  expect(cancelled.cut).toHaveBeenCalledTimes(2);
  expect(cancelled.reviewReady.mock.calls[0][0].names.get("tip").suggested).toBe("calf");
});

it("runs the pose worker after the original inspections even without an existing joint", async () => {
  const io = fixture();
  io.cut.mockResolvedValueOnce([ankleCut]);
  const evidence: WhiteArticulationEvidence[] = [{
    proximal:"hip",distal:"left",members:["hip","left"],family:"leg",
    root:{id:"hip",kind:"hip",source:"indexed-path"},
    joint:{center:[0,0,1],axis:[0,0,1],radius:1,bendDegrees:35},sections:{proximal:3,distal:3},
    terminal:"foot-like",contact:{site:"terminal",state:"unknown"},jointContact:{site:"joint",state:"unknown"},
  }];
  const measureArticulation = vi.fn<NonNullable<Parameters<typeof analyzeWhiteMesh>[2]["measureArticulation"]>>()
    .mockImplementation(async () => {
      expect(io.inspect).toHaveBeenCalledTimes(3);
      return evidence;
    });
  const result = await analyzeWhiteMesh(groups,7,{...io,measureArticulation});
  expect(measureArticulation.mock.calls[0]).toEqual([
    expect.arrayContaining([groups[3],groups[4]]),[],expect.objectContaining({legTips:["left","right"]}),
    [oldCut],[ankleCut.anchor],[],
  ]);
  expect(result?.articulation).toBe(evidence);
  expect(result?.cuts).toEqual([oldCut,ankleCut]);
  expect(result?.articulationPostures?.some(pose=>pose.kind==="airborne")).toBeFalsy();
  expect(io.reviewReady.mock.calls[0][0].articulation).toBeUndefined();

  const machinery = fixture(answers.map(answer=>({...answer,parts:answer.parts.map(([id,name])=>
    [id,id===2 ? "fairing" : id===3 ? "platform" : id===4 || id===5 ? "control arm" : name])})));
  await analyzeWhiteMesh(groups,7,{...machinery,measureArticulation});
  expect(measureArticulation).toHaveBeenCalledTimes(1);
});

it("keeps a single torso and later pelvis as local hypotheses without adding a visual inspection", async () => {
  const observations = answers.map((answer,i)=>({...answer,parts:answer.parts.map(([id,name])=>
    [id,id===2 ? (i===0 ? "躯干" : "外套") : id===3 ? (i===1 ? "骨盆" : "衣片") : name])}));
  const io = fixture(observations);
  const measureArticulation = vi.fn<NonNullable<Parameters<typeof analyzeWhiteMesh>[2]["measureArticulation"]>>()
    .mockResolvedValue([]);
  const result = await analyzeWhiteMesh(groups,7,{...io,measureArticulation});
  expect(result?.calls).toBe(3);
  expect(io.cut).toHaveBeenCalledTimes(1);
  expect(measureArticulation.mock.calls[0][2]).toMatchObject({
    lower:"hip",weakRoots:["hip"],trunkCandidates:["chest","hip"],
  });
  expect(result?.articulation).toEqual([]);
  expect(result?.names.get("left")?.suggested).toBe("leg");
});

const crowded = [group("whole shoe",0,1,2),group("inner panel",3),group("outer panel",4),
  group("torso",5),group("other 0",6,7),...Array.from({length:43},(_,i)=>group("other "+(i+1),i+8))];
const shoeProposal: WhiteCut = {parent:"whole shoe",reviewOnly:true,
  children:[group("shoe-side",0),group("adjacent-side",1,2)],
  shoe:{panels:["inner panel","outer panel"],partitionPlane:{center:[0,0,0],axis:[0,0,-1]}},
};
function shoeFixture() {
  const io = fixture([
    {parts:[[1,"鞋"],[2,"裤腿"],[3,"裤腿"],[4,"胸部"]],split:[]},
    {parts:[[1,"鞋"],[2,"裤腿"],[3,"小腿"],[4,"胸部"]],split:[]},
    {parts:[[3,"裤腿"]],split:[]},
  ]);
  const topology = async (regions: Group[]) => ({
    bounds:Object.fromEntries(regions.map(g=>[g.id,[0,0,0,12,14,40]])),
    joins:["inner panel","outer panel"].map(b=>({a:"whole shoe",b,edges:6,length:15,angle:0,sharp:0})),
  });
  return {...io,topology,measureArticulation:vi.fn(async (): Promise<WhiteArticulationEvidence[]> => [])};
}

it("adds an optional local shoe split with all visual slots used and retains an earlier cut", async () => {
  const io = shoeFixture();
  const existing = {...ankleCut,parent:"other 0",children:[group("older a",6),group("older b",7)]};
  io.cut.mockReset().mockResolvedValueOnce([existing]).mockResolvedValueOnce([shoeProposal]);
  const result = await analyzeWhiteMesh(crowded,51,io);
  expect(io.inspect.mock.calls[0][0].visible[0]).toHaveLength(48);
  expect(io.inspect).toHaveBeenCalledTimes(3);
  expect(io.cut.mock.calls[1][6]).toEqual({parent:"whole shoe",panels:["inner panel","outer panel"]});
  expect(result?.cuts).toEqual([existing,shoeProposal]);
  expect(result?.names.get("whole shoe")).toMatchObject({mixedEnd:true,choices:["鞋"]});
  expect(result?.names.get("whole shoe")?.suggested).toBeUndefined();
  expect(result?.names.get("shoe-side")).toEqual({number:51,choices:[]});
  expect(result?.names.get("adjacent-side")).toEqual({number:52,choices:[]});
  expect(result?.merges).toEqual([]);
  expect(io.reviewReady.mock.calls.at(-1)?.[0].cuts).toEqual([existing]);
});

it("retains the mixed warning when a local shoe split fails, overlaps, or arrives after cancellation", async () => {
  const invalid = {...shoeProposal,children:[group("shoe-side",0,1),group("adjacent-side",1,2)]};
  for (const answer of [null,[invalid]]) {
    const io = shoeFixture();
    io.cut.mockReset().mockResolvedValueOnce([]).mockResolvedValueOnce(answer);
    const result = await analyzeWhiteMesh(crowded,51,io);
    expect(result?.cuts).toEqual([]);
    expect(result?.names.get("whole shoe")?.mixedEnd).toBe(true);
    expect(result?.names.get("whole shoe")?.suggested).toBeUndefined();
  }
  const io = shoeFixture();
  io.cut.mockReset().mockResolvedValueOnce([]).mockImplementationOnce(async () => {
    io.current.mockReturnValue(false);
    return [shoeProposal];
  });
  await expect(analyzeWhiteMesh(crowded,51,io)).rejects.toMatchObject({name:"AbortError"});
  expect(io.reviewReady.mock.calls.at(-1)?.[0].names.get("whole shoe")?.mixedEnd).toBe(true);
  expect(io.reviewReady.mock.calls.at(-1)?.[0].cuts).toEqual([]);
});

it("withdraws the whole fist label only for a verified wrist partition, without another AI request",async ()=>{
  const parent="geometry:0:7:hand", sleeve="geometry:0:7:sleeve";
  const input=[group(parent,0,1,2),group(sleeve,3),group("head",4)];
  const raw={parts:[[1,"拳头"],[2,"衣袖"],[3,"头部"]],split:[]};
  const proposal:WhiteCut={parent,children:[group("hand",0,1),group("cuff",2)],reviewOnly:true,
    wrist:{panels:[sleeve],partitionPlane:{center:[0,0,0],axis:[1,0,0]}}};
  for (const valid of [true,false]) {
    const io=fixture([raw,raw]);
    io.cut.mockReset().mockImplementation(async (_g,_r,_b,_e,_a,_c,plan)=>
      plan?.kind==="wrist" ? [valid ? proposal : {...proposal,children:[group("hand",0,1),group("cuff",1,2)]}] : []);
    const result=await analyzeWhiteMesh(input,5,{...io,topology:async g=>({
      ...await io.topology(g),joins:[{a:parent,b:sleeve,length:20,angle:20,sharp:0,edges:8}],
    })});
    expect(io.inspect).toHaveBeenCalledTimes(2);
    expect(result?.cuts).toEqual(valid ? [proposal] : []);
    expect(result?.names.get(parent)?.suggested).toBe(valid ? undefined : "拳头");
    if (valid) {
      expect(result?.names.get(parent)?.mixedWrist).toBe(true);
      expect(result?.names.get("hand")).toEqual({number:4,choices:["拳头"]});
      expect(result?.names.get("cuff")).toEqual({number:5,choices:[]});
    }
  }
});
