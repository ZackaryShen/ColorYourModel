import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { createElement, useEffect } from "react";
import { expect, it } from "vitest";
import { GeometryReview, useGeometryReview } from "./GeometryReview";
import type { GeometryClass } from "./geometryClasses";
import type { WhiteName } from "./whiteReview";
import type { PoseDecision } from "./whitePoseVote";
import type { ReverseLimbEvidence } from "./whiteReverseEvidence";

it("leaves disputed names pending until chosen, without joining or retaining stale faces", () => {
  const ranges = [{ firstFace: 0, endFace: 4 }];
  const { result } = renderHook(() => useGeometryReview([], ranges, true));
  act(() => result.current.setLabels([1,1,2,2]));
  const conflict: GeometryClass = {
    name: "后摇臂", numbers: [4], members: [result.current.eligible[0]],
    evidence: { image: 1, point: [.7,.6] },
    other: { image: 2, name: "后轮毂", point: [.6,.5], previous: true },
  };
  act(() => result.current.setClassification({ guide: "", classes: [], conflicts: [conflict] }));
  expect(result.current.selected).toEqual([]);
  for (const [choice, name] of [["other", "后轮毂"], ["current", "后摇臂"]]) {
    act(() => result.current.setChoices(new Map([[conflict, choice]])));
    expect(result.current.selected).toMatchObject([{ name, faceIndices: [0,1] }]);
    expect(result.current.approved.size).toBe(0);
  }
  act(() => result.current.setUseNames(false));
  expect(result.current.selected).toEqual([]);
  act(() => {
    result.current.setUseNames(true);
    result.current.setLabels([1,2,1,2]);
  });
  expect(result.current.selected).toEqual([]);
  expect(result.current.conflicts).toEqual([]);
});

it("keeps the saddle halves selectable apart from unnamed CYM groups and ignores stale fits", () => {
  const ranges = [{firstFace:0,endFace:3},{firstFace:3,endFace:6}];
  const { result } = renderHook(() => useGeometryReview([], ranges, true));
  act(() => result.current.setLabels([1,2,2,3,3,3], {saddle:[[0,1],[4,5]]}));
  expect(result.current.selected?.map(g => g.faceIndices)).toEqual([[0,1],[4,5]]);
  expect(result.current.remaining.map(g => g.faceIndices)).toEqual([[2],[3]]);
  act(() => result.current.pick(0));
  act(() => result.current.setPending(true));
  expect(result.current.selected?.flatMap(g => g.faceIndices).sort()).toEqual([2,3,4,5]);
  act(() => result.current.setLabels([1,2,2,3,3,3]));
  expect(result.current.groups.some(g => g.name.includes("座垫"))).toBe(false);
});

it("limits only the initial local selection and keeps small shells individually pickable", () => {
  const { result } = renderHook(() => useGeometryReview([], undefined, true));
  const groups = Array.from({length: 101}, (_, i) => ({
    id: String(i), name: String(i), source: null, faceIndices: i === 100 ? [100,101] : [i],
  }));
  act(() => { result.current.showLocal({groups, pending: 101, split: 0}); });
  expect(result.current.selected?.length).toBe(100);
  expect(result.current.selected?.[0].faceIndices).toEqual([100,101]);
  act(() => result.current.pick(99));
  expect(result.current.selected?.length).toBe(101);
  act(() => result.current.setPending(false));
  expect(result.current.selected).toEqual([]);
  act(() => result.current.reset());
  expect(result.current.preview).toBeNull();
});

it("keeps white splits opt-in, inherits selection and restores the original regions", () => {
  const { result } = renderHook(() => useGeometryReview([], undefined, true));
  const group = { id:"a", name:"region", faceIndices:[0,1], source:null };
  const children = [0,1].map(i => ({...group,id:"a/cut"+i,faceIndices:[i]}));
  act(() => { result.current.showLocal({groups:[group],pending:1,split:0}); });
  act(() => result.current.showWhite({
    names:new Map([["a/cut0",{number:2,choices:["head"],suggested:"head"}]]),
    cuts:[{parent:"a",children}], guides:[], detailIds:[], calls:3, merges:[],
  }));
  expect(result.current.selected).toMatchObject([{name:"region",faceIndices:[0,1]}]);
  act(() => result.current.pick(0));
  act(() => result.current.toggleCut("a",true));
  expect(result.current.selected).toEqual([]);
  act(() => result.current.pick(0));
  expect(result.current.selected).toMatchObject([{name:"head",faceIndices:[0]}]);
  act(() => result.current.clearWhite());
  expect(result.current.selected).toEqual([]);
  expect(result.current.groups).toMatchObject([group]);
});

it("previews only approved full merges, preserving exclusions and name overrides", () => {
  const {result}=renderHook(()=>useGeometryReview([],undefined,true));
  const members=["a","b","c"];
  const groups=members.map((id,i)=>({id,name:id,faceIndices:[i],source:null}));
  act(()=>{ result.current.showLocal({groups,split:0,pending:3}); });
  act(()=>result.current.showWhite({
    names:new Map(members.map((id,i)=>[id,{number:i+1,choices:["shell"],suggested:"shell"}])),
    merges:[{name:"shell",members}],cuts:[],calls:2,guides:[],detailIds:[],
  }));
  expect(result.current.selected).toHaveLength(3);
  act(()=>result.current.setJoins(new Set(["a"])));
  expect(result.current.selected).toMatchObject([{name:"shell",faceIndices:[0,1,2]}]);
  act(()=>result.current.pick(1));
  expect(result.current.selected?.map(g=>g.faceIndices)).toEqual([[0],[2]]);
  act(()=>result.current.pick(1));
  act(()=>result.current.setNames(new Map([["a","shell"],["b","socket"],["c","shell"]])));
  expect(result.current.selected).toHaveLength(3);
  act(()=>result.current.clearWhite());
  expect(result.current.groups).toMatchObject(groups);
});

it("validates manual limb names, preserves chosen names and excludes overrides from merges", () => {
  const {result}=renderHook(()=>useGeometryReview([],undefined,true));
  const part=(id:string,faceIndices:number[])=>({id,name:id,faceIndices,source:null});
  const parent=part("parent",[0,1]), proximal=part("proximal",[2]), distal=part("distal",[3]);
  const isolated=part("isolated",[0]), remainder=part("remainder",[1]);
  const groups=[parent,proximal,distal];
  const names=new Map<string,WhiteName>([
    ["proximal",{number:2,choices:["arm","leg"],suggested:"arm",poseConflict:true}],
    ["distal",{number:3,choices:["arm"],suggested:"arm"}],
    ["isolated",{number:4,choices:["hem"]}],
    ["remainder",{number:5,choices:[]}],
  ]);
  act(()=>{result.current.showLocal({groups,split:0,pending:3});});
  act(()=>result.current.showWhite({
    names, cuts:[{parent:"parent",children:[isolated,remainder],limb:{proximal:"proximal",distal:"distal"}}],
    merges:[{members:["proximal","distal"],name:"arm"}], guides:[], detailIds:[], calls:3,
  }));
  expect(result.current.manuallyNameable).toEqual(new Set(["proximal"]));
  act(()=>result.current.setManualName("isolated","sleeve"));
  act(()=>result.current.setManualName("distal","fist"));
  for (const bad of ["", "　", "\t前臂", "前\u0085臂", "长".repeat(65)]) {
    act(()=>result.current.setManualName("proximal",bad));
  }
  expect(result.current.manualNames.size).toBe(0);
  act(()=>result.current.setJoins(new Set(["proximal"])));
  expect(result.current.selected).toHaveLength(2);
  act(()=>result.current.setManualName("proximal","arm"));
  expect(result.current.selected).toHaveLength(3);
  expect(result.current.canJoin(["proximal","distal"])).toBe(false);
  act(()=>result.current.setManualName("proximal"));
  expect(result.current.selected).toHaveLength(2);
  act(()=>result.current.toggleCut("parent",true));
  expect(result.current.manuallyNameable).toEqual(new Set(["proximal","isolated"]));
  act(()=>result.current.setNames(new Map(result.current.names).set("isolated","hem")));
  act(()=>result.current.setManualName("isolated","  左衣袖  "));
  act(()=>result.current.setManualName("remainder","mixed"));
  expect(result.current.manualNames).toEqual(new Map([["isolated","左衣袖"]]));
  expect(result.current.selected?.find(g=>g.id==="isolated")?.name).toBe("左衣袖");
  expect(result.current.names.get("isolated")).toBe("hem");
  expect(names.get("isolated")).toEqual({number:4,choices:["hem"]});
  act(()=>result.current.setManualName("isolated"));
  expect(result.current.selected?.find(g=>g.id==="isolated")?.name).toBe("hem");
  act(()=>result.current.clearWhite());
  expect(result.current.groups).toMatchObject(groups);
});

it("shows a pose candidate only after opening the split and keeps adoption and cancellation manual", () => {
  const group = {id:"whole",name:"Original region",faceIndices:[0,1],source:null};
  const forearm = {...group,id:"forearm",name:"Original section",faceIndices:[0]};
  const hand = {...group,id:"hand",name:"Other section",faceIndices:[1]};
  const poseEvidence: PoseDecision = {
    role:"arm",margin:3,scores:{arm:8,leg:5,unknown:2},members:[forearm.id,hand.id],
    reasons:[
      {code:"overview-view",role:"leg",members:[forearm.id,hand.id]},
      {code:"local-view",role:"arm",members:[forearm.id,hand.id]},
    ],
    suggestions:{forearm:"Forearm"},
  };
  function Harness() {
    const review = useGeometryReview([],undefined,false);
    useEffect(() => {
      review.showLocal({groups:[group],pending:1,split:0});
      review.showWhite({
        names:new Map<string, WhiteName>([
          [forearm.id,{number:25,choices:["Calf","Forearm"],poseConflict:true,poseEvidence,poseSuggestion:"Forearm"}],
          [hand.id,{number:28,choices:["Fist"],suggested:"Fist"}],
        ]),
        cuts:[{parent:group.id,children:[forearm,hand]}],
        merges:[{name:"Forearm",members:[forearm.id,hand.id]}],guides:[],detailIds:[],calls:3,
      });
    },[]);
    return createElement("div",null,
      createElement(GeometryReview,{review,zh:false,disabled:false,onPickStart:()=>{},items:[],onClassify:()=>{},references:[]}),
      createElement("output",null,review.selected?.map(part=>part.name).join("|")));
  }
  render(createElement(Harness));
  const output = screen.getByRole("status");
  expect(output.textContent).toBe("Original region");
  expect(screen.queryByLabelText("Region name 25")).toBeNull();
  const split = screen.getByRole("checkbox",{name:/Preview and use OpenSCAD split/});
  fireEvent.click(split);
  const name = screen.getByLabelText("Region name 25") as HTMLSelectElement;
  expect(name.value).toBe("");
  expect(screen.getByText(/Pose suggestion Forearm/)).toBeTruthy();
  expect(screen.getByText(/1 names agree, 1 need review/)).toBeTruthy();
  fireEvent.click(screen.getByText("Competing whole-body pose evidence"));
  expect(screen.getByText(/Overview favors leg/)).toBeTruthy();
  expect(screen.getByText(/Close-up favors arm/)).toBeTruthy();
  expect(output.textContent).toBe("Original section|Fist");
  fireEvent.change(name,{target:{value:"Forearm"}});
  expect(output.textContent).toBe("Forearm|Fist");
  expect(screen.getByText("Manually selected")).toBeTruthy();
  expect((screen.getByRole("checkbox",{name:/Merge Forearm/}) as HTMLInputElement).disabled).toBe(true);
  fireEvent.change(name,{target:{value:""}});
  expect(output.textContent).toBe("Original section|Fist");
  fireEvent.click(split);
  expect(output.textContent).toBe("Original region");
  fireEvent.click(screen.getByText("Discard AI suggestions"));
  expect(screen.queryByText("Multi-view mesh review")).toBeNull();
  expect(output.textContent).toBe("Original region");
});

it("keeps an anchor-guided partition off until selected and lets both children be named", () => {
  const {result}=renderHook(()=>useGeometryReview([],undefined,true));
  const group={id:"leg",name:"Original leg",faceIndices:[0,1],source:null};
  const children=["shoe","shin"].map((id,i)=>({...group,id,name:id,faceIndices:[i]}));
  act(()=>result.current.showLocal({groups:[group],split:0,pending:1}));
  act(()=>result.current.showWhite({
    names:new Map(children.map(({id},i)=>[id,{number:49+i,choices:[]}])),
    cuts:[{parent:group.id,children,reviewOnly:true,
      anchor:{kind:"hip",root:"trunk",limb:"leg",center:[0,0,1],axis:[0,0,-1],radius:1,witnesses:["trunk","leg"],
        partitionPlane:{center:[0,0,0],axis:[0,0,-1]}}}],
    merges:[],guides:[],detailIds:[],calls:3,
  }));
  expect(result.current.selected).toMatchObject([group]);
  expect(result.current.manuallyNameable.size).toBe(0);
  act(()=>result.current.toggleCut("leg",true));
  expect(result.current.manuallyNameable).toEqual(new Set(["shoe","shin"]));
  act(()=>{
    result.current.setManualName("shoe","右鞋");
    result.current.setManualName("shin","右小腿");
  });
  expect(result.current.selected).toMatchObject([
    {id:"shoe",name:"右鞋",faceIndices:[0]},{id:"shin",name:"右小腿",faceIndices:[1]},
  ]);
  act(()=>result.current.toggleCut("leg",false));
  expect(result.current.selected).toMatchObject([group]);
});

it("keeps reverse suggestions manual and identifies the two traced leg supports independently of raw choices", () => {
  const ids = ["a","b","left","right","effect"];
  const groups = ids.map((id,i)=>({id,name:id,faceIndices:[i],source:null}));
  const hips: ReverseLimbEvidence["hips"] = ["left","right"].map((limb,i)=>({
    kind:"hip",root:"hip",limb,center:[i,0,1],axis:[0,0,-1],radius:1,witnesses:["hip",limb],
  })) as ReverseLimbEvidence["hips"];
  const reverseEvidence: ReverseLimbEvidence = {
    proximal:"a",distal:"b",members:["a","b"],hips,
    legSupports:[{members:["left","effect"],center:[0,0,0]},{members:["right"],center:[1,0,0]}],
    extraContact:{member:"b",center:[2,0,0]},
    upperWitness:{proximalTube:{members:["a"],sections:5,length:1},terminal:{kind:"compact-end",reachRatio:1,relativeArea:1}},
  };
  function Harness() {
    const review = useGeometryReview([],undefined,false);
    useEffect(() => {
      review.showLocal({groups,pending:groups.length,split:0});
      review.showWhite({
        names:new Map<string, WhiteName>([
          ["a",{number:25,choices:["Calf"],suggested:"Calf",reverseEvidence,reverseSuggestion:{part:"forearm"}}],
          ["b",{number:28,choices:["Fist"],reverseEvidence,reverseSuggestion:{part:"hand",name:"Fist"}}],
          ["left",{number:15,choices:["Leg"],suggested:"Leg"}],
          ["right",{number:16,choices:["Leg"],suggested:"Leg"}],
          ["effect",{number:14,choices:["Effect"],suggested:"Effect"}],
        ]),
        cuts:[],merges:[{name:"Calf",members:["a","b"]}],guides:[],detailIds:[],calls:3,
      });
    },[]);
    return createElement("div",null,
      createElement(GeometryReview,{review,zh:false,disabled:false,onPickStart:()=>{},items:[],onClassify:()=>{},references:[]}),
      createElement("output",null,review.selected?.map(part=>part.name).join("|")));
  }
  render(createElement(Harness));
  const output = screen.getByRole("status");
  const name = screen.getByLabelText("Region name 25") as HTMLSelectElement;
  expect(name.value).toBe("");
  expect(name.querySelector('optgroup[label="Geometry suggestion"]')?.textContent).toBe("Forearm");
  expect(name.querySelector('optgroup[label="Original AI names"]')?.textContent).toBe("Calf");
  const hand = screen.getByLabelText("Region name 28") as HTMLSelectElement;
  expect(hand.querySelectorAll('option[value="Fist"]')).toHaveLength(1);
  expect(screen.getByText(/3 names agree, 2 need review/)).toBeTruthy();
  fireEvent.click(screen.getByText("Geometry checks on limb names"));
  const explanation = screen.getByText(/Each hip connects to a separate foot support/);
  expect(explanation.textContent).toContain("#15 / #16");
  expect(explanation.textContent).not.toContain("#14");
  fireEvent.change(name,{target:{value:"Forearm"}});
  expect(output.textContent).toContain("Forearm");
  expect((screen.getByRole("checkbox",{name:/Merge Calf/}) as HTMLInputElement).disabled).toBe(true);
});

it("shows measured contacts conservatively and keeps an overgrown limb-end name manual", () => {
  const regions = ["shoe","thigh","prop"].map((id,i)=>({id,name:id,faceIndices:[i],source:null}));
  function Harness() {
    const review = useGeometryReview([],undefined,true);
    useEffect(() => {
      review.showLocal({groups:regions,pending:regions.length,split:0});
      review.showWhite({
        names:new Map<string,WhiteName>([
          ["shoe",{number:20,choices:["鞋"],suggested:"鞋",mixedEnd:true}],
          ["thigh",{number:21,choices:["大腿"],suggested:"大腿"}],
          ["prop",{number:22,choices:["配件"],articulationSuggestion:{part:"held-object"}}],
        ]),
        articulationPostures:[
          {kind:"single-support",members:["shoe"]},
          {kind:"kneeling",members:["thigh"]},
          {kind:"held-object",members:["prop"]},
          {kind:"unknown",members:[]},
        ],
        cuts:[],merges:[],guides:[],detailIds:[],calls:3,
      });
    },[]);
    return createElement(GeometryReview,{
      review,zh:true,disabled:false,onPickStart:()=>{},items:[],onClassify:()=>{},references:[],
    });
  }
  render(createElement(Harness));
  fireEvent.click(screen.getByText("姿态与接触实测"));
  expect(screen.getByText(/单足接触.*#20/)).toBeTruthy();
  expect(screen.getByText(/膝部接触.*#21/)).toBeTruthy();
  expect(screen.getByText(/手持长物.*#22/)).toBeTruthy();
  expect(screen.getByText("姿态待核对")).toBeTruthy();
  expect(screen.queryByText("双足离地")).toBeNull();
  expect((screen.getByLabelText("分区名称 20") as HTMLSelectElement).value).toBe("");
  expect(screen.getByText("肢端分区延伸至相邻肢段，请检查边界")).toBeTruthy();
  const name = screen.getByLabelText("分区名称 22") as HTMLSelectElement;
  expect(name.value).toBe("");
  expect(name.querySelector('optgroup[label="姿态实测建议"]')?.textContent).toBe("手持物");
  fireEvent.change(name,{target:{value:"手持物"}});
  expect(name.value).toBe("手持物");
});

it.each(["shoe","wrist"] as const)("keeps %s names manual and restores the original region when unchecked", kind => {
  const wrist=kind==="wrist";
  const original={id:"original",name:"原混区",faceIndices:[0,1,2],source:null};
  const children=[
    {...original,id:"shoe-side",name:"原混区 · 1",faceIndices:[0]},
    {...original,id:"adjacent",name:"原混区 · 2",faceIndices:[1,2]},
  ];
  function Harness() {
    const review = useGeometryReview([],undefined,true);
    useEffect(() => {
      review.showLocal({groups:[original],pending:1,split:0});
      review.showWhite({
        names:new Map<string,WhiteName>([
          ["original",wrist ? {number:20,choices:["拳头"],mixedWrist:true} : {number:20,choices:["鞋","靴子"],mixedEnd:true}],
          ["shoe-side",{number:49,choices:wrist ? ["拳头"] : []}],["adjacent",{number:50,choices:[]}],
        ]),
        cuts:[{parent:"original",children,reviewOnly:true,[kind]:{panels:["a","b"],
          partitionPlane:{center:[0,0,0],axis:[0,0,1]}}}],
        merges:[],calls:3,guides:[],detailIds:[],
      });
    },[]);
    return createElement("div",null,
      createElement(GeometryReview,{review,zh:true,disabled:false,onPickStart:()=>{},items:[],onClassify:()=>{},references:[]}),
      createElement("output",null,review.selected?.map(group=>group.name).join("|")));
  }
  render(createElement(Harness));
  const checkbox = screen.getByRole("checkbox",{name:wrist ? /预览并采用手腕拆分/ : /预览并采用鞋侧拆分/}) as HTMLInputElement;
  expect(checkbox.checked).toBe(false);
  expect(checkbox.parentElement?.textContent).toContain(wrist ? "#49 手部候选 / #50 袖口侧待核对" : "#49 鞋侧候选 / #50 相邻肢段待核对");
  expect(screen.getByRole("status").textContent).toBe("原混区");
  fireEvent.click(checkbox);
  expect(screen.getByRole("status").textContent).toBe("原混区 · 1|原混区 · 2");
  for (const n of [49,50]) {
    const select = screen.getByLabelText("分区名称 "+n) as HTMLSelectElement;
    expect(select.value).toBe("");
    expect(select.options).toHaveLength(wrist && n===49 ? 2 : 1);
    expect(screen.getByLabelText("自填分区名称 "+n)).toBeTruthy();
  }
  fireEvent.click(checkbox);
  expect(screen.getByRole("status").textContent).toBe("原混区");
  expect((screen.getByLabelText("分区名称 20") as HTMLSelectElement).value).toBe("");
});

function NamedSelection({zh=false, disabled=false}: {zh?: boolean; disabled?: boolean}) {
  const r = useGeometryReview([], undefined, zh);
  useEffect(() => {
    const groups = Array.from({length:133}, (_, i) => ({
      id:String(i), name:"ID "+i, source:null, faceIndices:[2*i, 2*i+1],
    }));
    const children = ["left","right"].map((id,i) => ({id, name:id, source:null, faceIndices:[206+i]}));
    const names = new Map<string,WhiteName>();
    for (const [n,id] of ["0","1","100","101","102","103","left","right"].entries()) {
      names.set(id, {number:n+1, choices:["shell"], suggested:"shell"});
    }
    names.set("101",{number:4,choices:["arm","leg"],poseConflict:true});
    names.set("102",{number:5,choices:["leg"],poseSuggestion:"leg"});
    r.showLocal({groups,pending:groups.length,split:0});
    r.showWhite({names, cuts:[{parent:"103",children}], merges:[{name:"shell",members:["0","1"]}],
      guides:[],detailIds:[],calls:2});
  }, []);
  return createElement("div",null,
    createElement(GeometryReview,{review:r,zh,disabled,onPickStart:()=>{},items:[],onClassify:()=>{},references:[]}),
    createElement("output",null,JSON.stringify(r.selected?.map(g=>[g.name,g.faceIndices]))));
}

it("adds only currently named regions across the first 100, keeping manual names and unnamed selections", () => {
  const {rerender}=render(createElement(NamedSelection,{zh:true,disabled:true}));
  const selected=()=>JSON.parse(screen.getByRole("status").textContent!) as [string,number[]][];
  const add=()=>screen.getByText("补选有名称的分区");
  expect(screen.getByText("有名称的分区已选 2 / 4")).toBeTruthy();
  expect(add().matches(":disabled")).toBe(true);
  expect(selected()).toHaveLength(100);
  rerender(createElement(NamedSelection,{zh:true}));
  const input=screen.getByLabelText("自填分区名称 4");
  fireEvent.change(input,{target:{value:"自填手臂"}});
  fireEvent.keyDown(input,{key:"Enter"});
  expect(screen.getByText("有名称的分区已选 2 / 5")).toBeTruthy();
  expect(selected()).toHaveLength(100);
  fireEvent.click(add());
  expect(screen.getByText("有名称的分区已选 5 / 5")).toBeTruthy();
  expect(screen.queryByText("补选有名称的分区")).toBeNull();
  expect(selected()).toHaveLength(103);
  expect(selected()).toContainEqual(["ID 99",[198,199]]);
  expect(selected().slice(-3)).toEqual([["shell",[200,201]],["自填手臂",[202,203]],["shell",[206,207]]]);
  expect((screen.getByLabelText("分区名称 5") as HTMLSelectElement).value).toBe("");
  expect(screen.queryByLabelText("分区名称 7")).toBeNull();
  fireEvent.click(screen.getByLabelText("分区名称 3").closest("label")!.querySelector("input")!);
  expect(screen.getByText("有名称的分区已选 4 / 5")).toBeTruthy();
  expect(selected()).toHaveLength(102);
  fireEvent.change(screen.getByLabelText("分区名称 3"),{target:{value:""}});
  expect(screen.getByText("有名称的分区已选 4 / 4")).toBeTruthy();
  expect(screen.queryByText("补选有名称的分区")).toBeNull();
});

it("does not re-enable a dormant merge when adding named rows and follows only active split children", () => {
  render(createElement(NamedSelection));
  const merge=screen.getByRole("checkbox",{name:/Merge shell/}) as HTMLInputElement;
  const split=screen.getByRole("checkbox",{name:/Preview and use OpenSCAD split/});
  fireEvent.click(merge);
  expect(merge.checked).toBe(true);
  fireEvent.click(screen.getByLabelText("Region name 1").closest("label")!.querySelector("input")!);
  expect(merge.disabled).toBe(true);
  fireEvent.click(split);
  expect(screen.getByText("1 / 5 named regions selected")).toBeTruthy();
  fireEvent.click(screen.getByText("Select remaining named regions"));
  expect(screen.getByText("5 / 5 named regions selected")).toBeTruthy();
  expect(merge.disabled).toBe(false);
  expect(merge.checked).toBe(false);
  const selected=JSON.parse(screen.getByRole("status").textContent!);
  expect(selected.slice(-2)).toEqual([["shell",[206]],["shell",[207]]]);
  expect(selected.slice(0,2)).toEqual([["shell",[0,1]],["shell",[2,3]]]);
  fireEvent.click(split);
  expect(screen.getByText("3 / 4 named regions selected")).toBeTruthy();
});

it("starts with zero named selections when all rows are cleared and preserves an active user merge", () => {
  render(createElement(NamedSelection));
  const all=screen.getByRole("checkbox",{name:/Select all geometry regions/}) as HTMLInputElement;
  fireEvent.click(all);
  fireEvent.click(all);
  expect(screen.getByText("0 / 4 named regions selected")).toBeTruthy();
  expect(screen.getByRole("status").textContent).toBe("[]");
  fireEvent.click(screen.getByText("Select remaining named regions"));
  const merge=screen.getByRole("checkbox",{name:/Merge shell/}) as HTMLInputElement;
  fireEvent.click(merge);
  fireEvent.click(screen.getByLabelText("Region name 3").closest("label")!.querySelector("input")!);
  fireEvent.click(screen.getByText("Select remaining named regions"));
  expect(merge.checked).toBe(true);
  expect(screen.getByText("4 / 4 named regions selected")).toBeTruthy();
  expect(JSON.parse(screen.getByRole("status").textContent!)).toEqual([
    ["shell",[0,1,2,3]],["shell",[200,201]],["shell",[206,207]],
  ]);
});
