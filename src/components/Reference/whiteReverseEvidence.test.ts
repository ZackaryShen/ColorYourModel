import { describe, expect, it } from "vitest";
import { measureCutRim } from "./whiteLimbTrace";
import { measureWhiteReverseEvidence } from "./whiteReverseEvidence";
import type { WhiteCut } from "./whiteSplit";

function tube(detached = false) {
  const vertices: number[] = [], faces: number[] = [];
  for (const z of detached ? [0,4,4,8] : [0,4,8]) {
    for (let i=0;i<12;i++) {
      const a=i*Math.PI/6;
      vertices.push(2*Math.cos(a),2*Math.sin(a),z);
    }
  }
  for (const [from,to] of [[0,12],[detached ? 24 : 12,detached ? 36 : 24]]) {
    for (let i=0;i<12;i++) {
      const j=(i+1)%12;
      faces.push(from+i,from+j,to+j,from+i,to+j,to+i);
    }
  }
  const group = (id: string, start: number) => ({
    id:"geometry:0:model:"+id,name:id,source:null,faceIndices:Array.from({length:24},(_,i)=>start+i),
  });
  return {mesh:{vertices,faces},proximal:group("near",0),distal:group("far",24)};
}

describe("reverse limb geometry", () => {
  it("measures one original indexed joint rim and rotates its mesh-space frame", () => {
    const {mesh,proximal,distal}=tube();
    const rim=measureCutRim(mesh,proximal,distal,[0,0,1])!;
    expect(rim.radius).toBeCloseTo(Math.sqrt(12/Math.PI));
    expect(rim.center[2]).toBeCloseTo(4);
    expect(rim.axis).toEqual([0,0,1]);
    const rotated={...mesh,vertices:mesh.vertices.map((_,i)=>{
      const k=i-i%3;
      return [mesh.vertices[k],-mesh.vertices[k+2],mesh.vertices[k+1]][i%3];
    })};
    const turned=measureCutRim(rotated,proximal,distal,[0,-1,0])!;
    expect(turned.center[1]).toBeCloseTo(-4);
    expect(turned.axis).toEqual([0,-1,0]);
    expect(turned.radius).toBeCloseTo(rim.radius);
    expect(measureCutRim(mesh,proximal,distal,[1,0,0])).toBeUndefined();
  });

  it("rejects coincident cut edges that are disconnected in the indexed surface", () => {
    const {mesh,proximal,distal}=tube(true);
    expect(measureCutRim(mesh,proximal,distal,[0,0,1])).toBeUndefined();
  });

  it("rejects contour masks without two independent measured support owners", () => {
    const {mesh,proximal,distal}=tube();
    const cut: WhiteCut = {parent:"parent",children:[proximal,distal],joint:{
      axis:[0,0,1],center:[0,0,4],support:{end:1,boxes:[[0,20,20,20,20],[0,70,30,20,20],[1,45,10,5,5]],
        witnesses:[[ [[0,1]],[[1,1]] ],[ [[2,1]],[[3,1]] ],[ [[25,1]],[[26,1]] ]]},
    }};
    const evidence=measureWhiteReverseEvidence({mesh,groups:[proximal,distal],contacts:[cut],
      plan:{lower:proximal.id,tips:[proximal.id,distal.id],exclude:[],legHints:[proximal.id,distal.id]}});
    expect(evidence).toEqual([]);
  });
});
