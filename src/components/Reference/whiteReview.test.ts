// @vitest-environment node
import { expect, it } from "vitest";
import { createOpenSCAD } from "openscad-wasm";
import { detailTargets, applyWhitePoseVote, applyWhiteReverseEvidence, mergeWhiteRegions, namedGroups, readNames, reconcile,
  reviewWhiteCuts, splitTargets } from "./whiteReview";
import type { WhitePoseVote } from "./whitePoseVote";
import type { ReverseLimbEvidence } from "./whiteReverseEvidence";
import { splitWhiteMesh, type WhiteCut } from "./whiteSplit";

const numbers = new Map([["a",1], ["b",2], ["c",3]]);
const read = (parts: unknown[], split: number[] = []) => readNames({parts,split}, [[1,2],[1]], numbers);

it("rejects hidden, invented, disputed and split IDs and counts repeats once", () => {
  expect(() => readNames(null, [], numbers)).toThrow();
  const pass = read([[1,"hand"],[1,"foot"],[2,"seat"],[3,"back"],[4,"face"]], [2,3]);
  expect([...pass.names]).toEqual([]);
  expect([...pass.split]).toEqual(["b"]);
  expect(read([[1,"x".repeat(65)],[2,"\n"]]).names.size).toBe(0);
  expect(readNames({parts:[[1,"hand"]],split:[[1,2]]}, [[1,2]], numbers).split.size).toBe(0);
  const only = read([[1,"eye"],[1,"eye"]]);
  expect(reconcile(numbers,[only]).get("a")?.suggested).toBeUndefined();
});

it("keeps competing names manual and only surfaces a compatible name already observed", () => {
  const overview = read([[1,"左小腿"],[2,"拳头"]]);
  const detail = read([[1,"前侧的前臂"],[2,"脚"]]);
  const repeat = read([[1,"左小腿"],[2,"拳头"]]);
  const vote: WhitePoseVote = {hypotheses:[],decisions:[{
    members:["a","b"],role:"arm",margin:4,scores:{arm:8,leg:4,unknown:2},reasons:[],
    suggestions:{a:"前侧的前臂",b:"左手"},
  }]};
  const passes = [overview,detail,repeat];
  const rows = reconcile(numbers,passes);
  expect(rows.get("a")?.suggested).toBe("左小腿");
  applyWhitePoseVote(rows,vote,passes,[],new Set(["a","b"]));
  expect(rows.get("a")).toMatchObject({poseSuggestion:"前侧的前臂",poseConflict:true});
  expect(rows.get("a")?.suggested).toBeUndefined();
  expect(rows.get("b")?.poseSuggestion).toBeUndefined();
  expect(rows.get("b")?.suggested).toBeUndefined();

  const abstention = reconcile(numbers,passes);
  const unresolved: WhitePoseVote = {hypotheses:[],decisions:[{...vote.decisions[0],role:"unknown",suggestions:{}}]};
  applyWhitePoseVote(abstention,unresolved,passes,[],new Set(["a","b"]));
  expect(abstention.get("a")).toMatchObject({poseConflict:true});
  expect(abstention.get("a")?.suggested).toBeUndefined();
  const noSkeleton = reconcile(numbers,passes);
  applyWhitePoseVote(noSkeleton,{hypotheses:[],decisions:[]},passes,[],new Set(["a","b"]));
  expect(noSkeleton).toEqual(reconcile(numbers,passes));
  const split = reconcile(numbers,passes);
  applyWhitePoseVote(split,vote,[...passes,read([],[1])],[],new Set(["a","b"]));
  expect(split.get("a")?.poseSuggestion).toBeUndefined();

  const attached = reconcile(numbers,passes);
  const conflicting = attached.get("a")!;
  delete conflicting.suggested;
  conflicting.skeletalConflict = {partner:"c",root:"lower"};
  applyWhitePoseVote(attached,vote,passes,[],new Set(["a","b"]));
  expect(attached.get("a")).toEqual({
    number:1,choices:["左小腿","前侧的前臂"],skeletalConflict:{partner:"c",root:"lower"},
  });

  const a = "geometry:0:2:a", b = "geometry:0:2:b";
  const mergeNumbers = new Map([[a,1],[b,2]]);
  const repeated = readNames({parts:[[1,"前臂"],[2,"前臂"]],split:[]},[[1,2]],mergeNumbers);
  const mergeRows = reconcile(mergeNumbers,[repeated,repeated]);
  mergeRows.get(a)!.poseSuggestion = "前臂";
  const graph = {bounds:{},joins:[{a,b,edges:3,length:10,angle:0,sharp:0}]};
  expect(mergeWhiteRegions(graph,[repeated,repeated],mergeRows,[])).toEqual([]);
  delete mergeRows.get(a)!.poseSuggestion;
  expect(mergeWhiteRegions(graph,[repeated,repeated],mergeRows,[])).toEqual([{name:"前臂",members:[a,b]}]);
});

it("allows two agreeing observations but preserves qualifiers and vetoes a split", () => {
  const a = read([[1,"油箱"],[2,"左手"]]);
  const b = read([[1,"坐垫"],[2,"右手"]]);
  const c = read([[1,"座椅"]]);
  const result = reconcile(numbers,[a,b,c]);
  expect(result.get("a")).toEqual({number:1, choices:["坐垫","油箱"], suggested:"坐垫"});
  expect(result.get("b")?.suggested).toBeUndefined();
  expect(reconcile(numbers,[read([],[1]),b,c]).get("a")?.suggested).toBeUndefined();
});

it("vetoes a repeated calf name without dropping AI options and only suggests a hand after independent evidence", () => {
  const a = "geometry:0:8:a", b = "geometry:0:8:b", c = "geometry:0:8:c";
  const map = new Map([[a,1],[b,2],[c,3]]);
  const overview = readNames({parts:[[1,"小腿末端"],[2,"拳头"],[3,"小腿末端"]],split:[]},[[1,2,3]],map);
  const second = readNames({parts:[[1,"小腿末端"],[3,"小腿末端"]],split:[]},[[1,2,3]],map);
  const passes = [overview,second];
  const rows = reconcile(map,passes);
  const hips: ReverseLimbEvidence["hips"] = [c,"other leg"].map((limb,i) => ({
    kind:"hip",center:[i,0,1],axis:[0,0,-1],radius:1,root:"torso",limb,witnesses:["torso",limb],
  })) as ReverseLimbEvidence["hips"];
  const evidence: ReverseLimbEvidence = {proximal:a,distal:b,members:[a,b],hips,
    legSupports:[{members:[c],center:[0,0,0]},{members:["other leg"],center:[1,0,0]}],
    extraContact:{member:b,center:[2,0,0]}};
  const visible = new Set([a,b,c]);
  const vote: WhitePoseVote = {hypotheses:[],decisions:[]};
  const weak = applyWhiteReverseEvidence(rows,[evidence],vote,passes,visible);
  expect(weak.get(a)?.choices).toEqual(["小腿末端"]);
  expect(weak.get(a)?.suggested).toBeUndefined();
  expect(weak.get(a)?.reverseSuggestion).toBeUndefined();
  expect(weak.get(b)).toBe(rows.get(b));
  expect(weak.get(c)?.suggested).toBe("小腿末端");
  expect(rows.get(a)?.suggested).toBe("小腿末端");
  const graph = {bounds:{},joins:[{a,b:c,edges:3,length:14,angle:0,sharp:0}]};
  expect(mergeWhiteRegions(graph,passes,rows,[])).toHaveLength(1);
  expect(mergeWhiteRegions(graph,passes,weak,[])).toEqual([]);

  evidence.upperWitness = {
    proximalTube:{members:[a],sections:4,length:4},
    terminal:{kind:"compact-end",reachRatio:1.2,relativeArea:.6},
  };
  const arm = applyWhiteReverseEvidence(rows,[evidence],vote,passes,visible);
  expect(arm.get(a)?.reverseSuggestion).toEqual({part:"forearm",name:undefined});
  expect(arm.get(b)?.reverseSuggestion).toEqual({part:"hand",name:"拳头"});
  const elbow = new Map(rows).set(b,{number:2,choices:["手肘","鞋"]});
  expect(applyWhiteReverseEvidence(elbow,[evidence],vote,passes,visible).get(b)?.reverseSuggestion)
    .toEqual({part:"hand",name:undefined});
  const retained = new Map(rows).set(b,{number:2,choices:["拳头"],suggested:"拳头"});
  expect(applyWhiteReverseEvidence(retained,[evidence],vote,passes,visible).get(b)).toBe(retained.get(b));

  vote.decisions = [{members:[a],role:"leg",margin:4,scores:{leg:9,arm:5,unknown:5},reasons:[],suggestions:{}}];
  expect(applyWhiteReverseEvidence(rows,[evidence],vote,passes,visible).get(a)).toBe(rows.get(a));
});

it("reserves space for both children and caps worker jobs", () => {
  const groups = ["a","b"].map(id => ({id,name:id,faceIndices:[0],source:null}));
  const first = read([[1,"head"]],[2]);
  const full = new Map(Array.from({length:48},(_,i) => [String(i),i+1] as const));
  expect(splitTargets(groups, first, full)).toHaveLength(0);
  expect(splitTargets(groups, first, numbers).map(g=>g.id)).toEqual(["b","a"]);
});

it("blocks a held-object boundary even if a third region could join both sides indirectly", () => {
  const ids = ["geometry:0:8:hand","geometry:0:8:sleeve","geometry:0:8:object"];
  const [hand,sleeve,object] = ids;
  const numbers = new Map(ids.map((id,i)=>[id,i+1]));
  const same = readNames({parts:[[1,"shell"],[2,"shell"],[3,"shell"]],split:[]},[[1,2,3]],numbers);
  const passes = [same,same];
  const names = reconcile(numbers,passes);
  const edge = (a: string,b: string,length: number) => ({a,b,edges:4,length,angle:0,sharp:0});
  const graph = {bounds:{},joins:[edge(hand,sleeve,20),edge(sleeve,object,10)]};
  expect(mergeWhiteRegions(graph,passes,names,[])).toEqual([{name:"shell",members:ids}]);
  expect(mergeWhiteRegions(graph,passes,names,[],undefined,[[hand,object]]))
    .toEqual([{name:"shell",members:[hand,sleeve]}]);
});

it("keeps a visible limb continuation manual when AI omits it and leaves the remainder unnamed", () => {
  const part=(id:string,faceIndices:number[])=>({id,faceIndices,name:id,source:null});
  const proximal=part("proximal",[0]), distal=part("distal",[1]), parent=part("parent",[2,3]);
  const groups=[proximal,distal,parent];
  const cut: WhiteCut={parent:parent.id,limb:{proximal:proximal.id,distal:distal.id},
    children:[part("isolated",[2]),part("remainder",[3])]};
  const numbers=new Map([...groups,...cut.children].map((g,i)=>[g.id,i+1]));
  const reverseShown=[[1,2,4,5]], detailShown=[[1,2,4]];
  const second=readNames({parts:[[5,"cloud"]],split:[4]},reverseShown,numbers);
  const detail=readNames({parts:[],split:[]},detailShown,numbers);
  const params={second,detail,reverseShown,detailShown,numbers,branches:[]};
  expect(reviewWhiteCuts([cut],{...params,detailShown:[[1,2]]})).toEqual([]);
  const cuts=reviewWhiteCuts([cut],params);
  expect(cuts).toEqual([{...cut,reviewOnly:true}]);
  const names=reconcile(numbers,[second,detail],cuts);
  expect(names.get("parent")).toEqual({number:3,choices:[]});
  expect(names.get("isolated")).toEqual({number:4,choices:[]});
  expect(names.get("remainder")).toEqual({number:5,choices:[]});
  const review={names,cuts,guides:[],detailIds:detailShown,merges:[],calls:3};
  expect(namedGroups(groups,review,new Set(),new Map())).toEqual(groups);
  expect(namedGroups(groups,review,new Set(["parent"]),new Map())).toEqual([proximal,distal,...cut.children]);
});

it("checks a real OpenSCAD split for lossless face ownership and rejects a uniform tube", async () => {
  const run = (neck: number) => {
    const vertices: number[] = [], faces: number[] = [];
    const n = 12;
    for (const [i,z] of [-6,-3,-.5,.5,3,6].entries()) {
      const r = Math.abs(z)<1 ? neck : 2;
      for (let j=0; j<n; j++) {
        const angle = j*2*Math.PI/n;
        vertices.push(r*Math.cos(angle),r*Math.sin(angle),z);
        if (i) {
          const a = i*n+j, b = i*n+(j+1)%n;
          faces.push(a-n,b-n,a, a,b-n,b);
        }
      }
    }
    const group = {id:"a",name:"region",faceIndices:Array.from({length:faces.length/3},(_,i)=>i),source:null};
    return splitWhiteMesh({mode:"white-split", mesh:{vertices,faces}, groups:[group],requested:[]},
      async source => (await createOpenSCAD({print(){},printErr(){}})).renderToStl(source));
  };
  expect(await run(2)).toEqual([]);
  const [cut] = await run(.5);
  expect(cut.children).toHaveLength(2);
  expect(cut.children.every(g=>g.faceIndices.length)).toBe(true);
  expect(cut.children.flatMap(g=>g.faceIndices).sort((a,b)=>a-b)).toEqual(Array.from({length:120},(_,i)=>i));
});

it("reviews dense figure regions and overlooked limbs before repeated scenery disagreements",()=>{
  const groups=Array.from({length:15},(_,i)=>({
    id:String(i),name:"",source:null,faceIndices:Array(i===14 ? 500 : 10).fill(i),
  }));
  const ids=new Map(groups.map((g,i)=>[g.id,i+1]));
  const first=readNames({parts:groups.map((_,i)=>[i+1,i===14 ? "头发" : i===13 ? "裤腿" : "特效"]),split:[]},[[...ids.values()]],ids);
  const second={...first,names:new Map(first.names)};
  for(let i=0;i<13;i++) second.names.set(String(i),"岩石");
  second.names.delete("13");
  expect(detailTargets(groups,[],first,second,ids)).toEqual(groups.slice(0,12));
  const focus=detailTargets(groups,[],first,second,ids,true);
  expect(focus).toHaveLength(12);
  expect(focus.slice(0,2)).toEqual([groups[14],groups[13]]);
});
