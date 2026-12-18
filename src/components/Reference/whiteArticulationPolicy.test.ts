import { describe, expect, it } from "vitest";
import { reviewWhiteArticulation } from "./whiteArticulationPolicy";
import type { WhiteArticulationEvidence as Chain } from "./whiteArticulation";
import type { WhiteName } from "./whiteReview";
import type { Topology } from "./whiteTopology";

function leg(side:string, state:Chain["contact"]["state"]):Chain {
  return {
    proximal:side+"shin", distal:side+"shoe", members:[side+"shin",side+"shoe"],family:"leg",
    root:{kind:"hip",id:"hips",source:"region-path"},summary:"ankle",
    joint:{axis:[0,1,0],center:[0,0,2],radius:1,bendDegrees:70},sections:{proximal:0,distal:0},
    terminal:"foot-like",contact:{state,site:"terminal",reference:"base"},jointContact:{site:"joint",state:"unknown"},
  };
}
function review(evidence:Chain[], extra:Record<string,string[]>={}, graph?:Topology) {
  const names=new Map<string,WhiteName>();
  for (const [key,choices] of Object.entries({ashoe:["脚"],bshoe:["鞋"],ashin:["小腿"],bshin:["小腿"],...extra})) {
    names.set(key,{number:names.size+1,choices,suggested:choices.length===1 ? choices[0] : undefined});
  }
  return reviewWhiteArticulation({names,graph,evidence,visible:new Set(names.keys()),passes:[],
    poseVote:{decisions:[],hypotheses:[]}});
}
const kinds=(...rows:Chain[])=>review(rows).postures.map(p=>p.kind);

describe("articulated pose after multiview voting",()=>{
  it("requires two independent legs and one measured reference for a global posture",()=>{
    const a=leg("a","clearance"), b=leg("b","clearance");
    expect(kinds(a,b)).toEqual(["airborne"]);
    expect(kinds(a,leg("b","supported"))).toEqual(["single-support"]);
    expect(kinds(a,leg("b","unknown"))).toEqual(["raised"]);
    expect(kinds(leg("a","unknown"))).toEqual([]);
    expect(kinds(a,a)).toEqual(["raised"]);
    expect(kinds(a,{...b,root:{...b.root!,id:"other"}})).not.toContain("airborne");
    expect(kinds(a,{...b,contact:{...b.contact,reference:"ledge"}})).not.toContain("airborne");
    expect(kinds(a,{...b,members:[...b.members,a.proximal]})).not.toContain("airborne");
  });

  it("recognizes a bent grounded knee separately from a grounded foot",()=>{
    const knee:Chain={...leg("a","unknown"),summary:"knee",terminal:"unknown",
      jointContact:{site:"joint",state:"supported",reference:"deck"}};
    expect(kinds(knee)).toEqual(["kneeling"]);
    expect(kinds({...knee,joint:{...knee.joint,bendDegrees:12}})).toEqual([]);
    expect(kinds({...knee,jointContact:{site:"joint",state:"clearance",reference:"deck"}})).toEqual([]);
    expect(kinds(knee,leg("a","clearance"),leg("b","supported"))).not.toContain("single-support");
  });

  it("protects the grip and never picks a side when the names disagree",()=>{
    const grip:Chain={...leg("a","unknown"),family:"arm",terminal:"hand-like",summary:"wrist",
      root:{id:"torso",kind:"shoulder",source:"region-path"},
      object:{id:"prop",kind:"elongated-held-object",aspect:5}};
    const labels={ashoe:["左手","右手"],ashin:["前臂"],prop:["剑"]};
    const out=review([grip],labels);
    expect(out.postures.map(p=>p.kind)).toEqual(["held-object"]);
    expect(out.names.get(grip.distal)?.articulationSuggestion).toEqual({part:"hand"});
    expect(out.names.get("prop")?.suggested).toBe("剑");
    expect(out.mergeBlocks).toContainEqual([grip.distal,"prop"]);
    expect(review([grip],{...labels,prop:["支撑杆"]}).postures).toEqual([]);
    expect(review([{...grip,object:undefined}],labels).postures).toEqual([]);
  });

  it("offers a manual shin correction when two adjacent regions both look like shoes",()=>{
    const out=review([leg("a","clearance")],{ashin:["鞋","左踝"]});
    expect(out.names.get("ashin")?.articulationSuggestion).toEqual({part:"shin"});
    expect(out.names.get("ashin")?.suggested).toBeUndefined();
    expect(out.names.get("ashoe")?.suggested).toBe("脚");
  });

  it("flags a shoe spanning two independently joined trouser panels at different scales",()=>{
    const graph:Topology={bounds:{ashoe:[0,0,0,12,12,40],ashin:[0,0,11,12,12,52],bshin:[0,0,13,12,12,64]},
      joins:["ashin","bshin"].map(b=>({a:"ashoe",b,length:1,edges:8,angle:0,sharp:0}))};
    for (const scale of [.001,1000]) {
      graph.joins.forEach(j=>j.length=scale);
      const out=review([],{},graph);
      expect(out.names.get("ashoe")?.mixedEnd).toBe(true);
      expect(out.names.get("ashoe")?.suggested).toBeUndefined();
    }
    graph.joins[0].edges=1;
    expect(review([],{},graph).names.get("ashoe")?.suggested).toBe("脚");
  });
});
