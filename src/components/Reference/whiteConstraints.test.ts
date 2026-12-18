import { expect, it } from "vitest";
import { confirmedSkeletonPlan, poseSkeletonPlan, sameSkeletonPlan, skeletalConstraints } from "./whiteConstraints";
import { mergeWhiteRegions, reconcile, reviewWhiteCuts, type Names } from "./whiteReview";
import type { Branch, SkeletonPlan } from "./whiteSkeleton";

const plan: SkeletonPlan = {upper:"chest",lower:"waist",tips:["near","tip"],exclude:["deck"]};
const inspect = (names: Record<string,string>): Names =>
  ({names:new Map(Object.entries(names)),roll:0,merges:[],split:new Set()});
const joint = (root?: "upper" | "lower"): Branch => ({
  target:"tip",
  joint:{proximal:"near",distal:"tip",center:[0,0,0],axis:[1,0,0],radius:1,bendDegrees:65,root},
});

it("replaces a mistaken first landmark and leaves decoration outside the confirmed limbs", () => {
  const first = inspect({falseRoot:"头部",waist:"腰部",near:"下肢",tip:"脚",effect:"下肢",deck:"底座"});
  const later = inspect({falseRoot:"躯干",chest:"胸肩躯干",waist:"腰胯",near:"前臂",tip:"握拳的手",effect:"腿部特效",deck:"底座边缘"});
  const detail = inspect({falseRoot:"头发",chest:"胸部",near:"前臂",tip:"拳头",effect:"特效"});
  const active = new Set([...first.names.keys(),...later.names.keys()]);
  expect(confirmedSkeletonPlan(active,[first,later,detail])).toEqual({...plan,uncertain:["effect"]});
  expect(confirmedSkeletonPlan(active,[first])).toBeUndefined();
  expect(sameSkeletonPlan(plan,{...plan,uncertain:["effect"]})).toBe(false);
});

it("requires named limbs in the reviewed plan before applying section evidence", () => {
  const hypothesis = joint("upper");
  expect(skeletalConstraints([hypothesis],{...plan,tips:["near"]}).blocksMerge("near","tip")).toBe(false);
  expect(skeletalConstraints([hypothesis],plan).blocksMerge("tip","near")).toBe(true);
});

it("keeps disputed landmarks as weak junctions and removes props and replaced roots", () => {
  const first = inspect({chest:"头部",waist:"腰部",near:"小腿",tip:"鞋",shared:"裤腰"});
  const later = inspect({chest:"下摆",waist:"颈肩部",near:"前臂",tip:"拳头",ornament:"腿部特效",shared:"躯干"});
  const active = new Set([...first.names.keys(),...later.names.keys(),"newWaist"]);
  expect(poseSkeletonPlan(active,[first,later],plan)).toMatchObject({
    upper:"chest",lower:"waist",weakRoots:["chest","waist"],uncertain:["ornament"],
  });
  const detail = inspect({chest:"火焰特效",waist:"支撑",newWaist:"腰胯",shared:"小腿"});
  const overview = inspect({newWaist:"腰部"});
  expect(poseSkeletonPlan(active,[first,later,detail,overview],plan,{...plan,lower:"newWaist"}))
    .toMatchObject({upper:undefined,lower:"newWaist",weakRoots:[],uncertain:["chest","waist","ornament"],
      tips:["near","tip"],trunkCandidates:["shared"]});
});

it("keeps the correct supported hand, but leaves opposing repeated limb names manual", () => {
  const numbers = new Map([["near",1],["tip",2]]);
  const constraints = skeletalConstraints([joint("upper")],plan);
  const correct = [inspect({tip:"握拳的手"}),inspect({tip:"拳头"}),inspect({tip:"脚"})];
  expect(reconcile(numbers,correct,[],constraints).get("tip")?.suggested).toBe("握拳的手");
  const wrong = [inspect({tip:"脚"}),inspect({tip:"脚"}),inspect({tip:"拳头"})];
  expect(reconcile(numbers,wrong,[],constraints).get("tip")).toEqual({
    number:2,choices:["脚","拳头"],skeletalConflict:{partner:"near",root:"upper"},
  });
  expect(reconcile(numbers,wrong,[],skeletalConstraints([joint()],plan)).get("tip")?.suggested).toBe("脚");
  const upperOnly = skeletalConstraints([joint("upper")],{...plan,lower:undefined});
  expect(reconcile(numbers,wrong,[],upperOnly).get("tip")?.suggested).toBe("脚");
});

it("offers a measured cut for manual review when the reverse view requests another split", () => {
  const numbers = new Map([["near",25],["tip",28]]);
  const cut = {
    parent:"whole",joint:{center:[0,0,0],axis:[1,0,0]},
    children:["near","tip"].map((id,i) => ({id,name:id,faceIndices:[i],source:null})),
  };
  const second = {...inspect({near:"前臂"}),split:new Set(["tip"])};
  const detail = inspect({near:"前臂",tip:"握拳的手"});
  const evidence = {second,detail,numbers,branches:[joint()],reverseShown:[[25,28]],detailShown:[[25,28]]};
  const cuts = reviewWhiteCuts([cut],evidence);
  expect(cuts).toEqual([{...cut,reviewOnly:true}]);
  const names = reconcile(numbers,[second,detail],cuts);
  expect(names.get("near")).toEqual({number:25,choices:["前臂"]});
  expect(names.get("tip")?.choices).toEqual(["握拳的手"]);
  expect(reviewWhiteCuts([cut],{...evidence,branches:[]})).toEqual([]);
  expect(reviewWhiteCuts([cut],{...evidence,reverseShown:[[25],[28]]})).toEqual([]);
  expect(reviewWhiteCuts([cut],{...evidence,detail:inspect({near:"握拳的手",tip:"拳头"})})).toEqual([]);
  expect(reviewWhiteCuts([cut],{...evidence,detail:inspect({near:"前臂"})})).toEqual([]);
});

it("keeps a joint boundary from disappearing through another patch", () => {
  const ids = ["geometry:0:100:near","geometry:0:100:bridge","geometry:0:100:tip"];
  const [near, bridge, tip] = ids;
  const numbers = new Map(ids.map((id,i) => [id,i+1]));
  const pass = inspect({[near]:"手臂",[bridge]:"手臂",[tip]:"手臂"});
  const observations = [pass,pass];
  const names = reconcile(numbers,observations);
  const graph = {bounds:{},joins:[
    {a:near,b:bridge,edges:10,length:5,angle:10,sharp:0},
    {a:bridge,b:tip,edges:10,length:4,angle:10,sharp:0},
  ]};
  const branch: Branch = {target:tip,joint:{...joint().joint!,proximal:near,distal:tip}};
  expect(mergeWhiteRegions(graph,observations,names,[])[0].members).toEqual(ids);
  expect(mergeWhiteRegions(graph,observations,names,[],skeletalConstraints([branch],{...plan,tips:[near,tip]})))
    .toEqual([{name:"手臂",members:[near,bridge]}]);
});

it("does not invent a human plan for the motorcycle's swing arm", () => {
  const names = {near:"rear swing arm",tip:"front control arm",seat:"saddle",engine:"engine"};
  expect(confirmedSkeletonPlan(new Set(Object.keys(names)),[inspect(names),inspect(names)]))
    .toBeUndefined();
});
