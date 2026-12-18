import { act, renderHook } from "@testing-library/react";
import { expect, it } from "vitest";
import { useGeometryReview } from "./GeometryReview";
import type { GeometryClass } from "./geometryClasses";
import type { WhiteName } from "./whiteReview";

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
