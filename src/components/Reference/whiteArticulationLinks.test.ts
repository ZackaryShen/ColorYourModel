import { describe, expect, it } from "vitest";
import { measureArticulationLinks } from "./whiteArticulationLinks";
import { whiteTopology } from "./whiteTopology";
import { reviewWhiteArticulation } from "./whiteArticulationPolicy";

function assembly(clearance:number,rotate=false) {
  const vertices:number[]=[],faces:number[]=[];
  const ring=(z:number,x:number)=>{
    const start=vertices.length/3;
    for (let i=0;i<12;i++) {
      const theta=i*Math.PI/6;
      vertices.push(x+Math.cos(theta),Math.sin(theta),z);
    }
    return start;
  };
  const rings=[ring(0,0),ring(2,0),ring(7,0),ring(12,0),ring(16,0)];
  const groups=["toe","calf","thigh","body"].map((id,i)=>{
    const faceIndices:number[]=[];
    for (let j=0;j<12;j++) {
      const a=rings[i], b=rings[i+1], next=(j+1)%12;
      faceIndices.push(faces.length/3,faces.length/3+1);
      faces.push(a+j,a+next,b+next,a+j,b+next,b+j);
    }
    return {id,faceIndices,name:id,source:null};
  });
  const start=vertices.length/3;
  vertices.push(-9,-9,-clearance,9,-9,-clearance,9,9,-clearance,-9,9,-clearance);
  groups.push({id:"deck",faceIndices:[faces.length/3,faces.length/3+1],name:"deck",source:null});
  faces.push(start,start+1,start+2,start,start+2,start+3);
  if (rotate) for (let i=0;i<vertices.length;i+=3) {
    const y=vertices[i+1],z=vertices[i+2];
    vertices[i+1]=.6*y-.8*z;
    vertices[i+2]=.8*y+.6*z;
  }
  const mesh={vertices,faces};
  const tips=["toe","calf","thigh"];
  const plan={lower:"body",legTips:tips,tips,exclude:["deck"]};
  return {mesh,groups,plan,joins:whiteTopology({mode:"white-topology",mesh,groups}).joins};
}

describe("region path without a precomputed joint",()=>{
  it("uses the mesh plane and not a fixed print axis",()=>{
    for (const rotate of [true,false]) {
      expect(measureArticulationLinks(assembly(0,rotate),[])[0]).toMatchObject({
        proximal:"calf",distal:"toe",summary:"ankle",contact:{state:"supported",reference:"deck"},
      });
      expect(measureArticulationLinks(assembly(2,rotate),[])[0].contact.state).toBe("clearance");
    }
  });

  it("abstains when a path breaks or the reference plane is absent",()=>{
    const job=assembly(2);
    expect(measureArticulationLinks({...job,joins:job.joins.filter(j=>j.a!=="thigh" && j.b!=="thigh")},[])).toEqual([]);
    const rows=measureArticulationLinks({...job,plan:{...job.plan,exclude:[]}},[]);
    expect(rows[0]?.contact.state).toBe("unknown");
  });

  it("does not infer left or right from one directional guess",()=>{
    const evidence=measureArticulationLinks(assembly(2),[]);
    const names=new Map([["calf",{number:1,choices:["小腿"]}],["toe",{number:2,choices:["左脚"]}]]);
    const result=reviewWhiteArticulation({evidence,names,poseVote:{decisions:[],hypotheses:[]},
      passes:[],visible:new Set(names.keys())});
    expect(result.names.get("toe")?.articulationSuggestion).toEqual({part:"foot"});
  });
});
