import { describe, expect, it } from "vitest";
import { Vector3 } from "three";
import { anchoredLimbCandidates, ankleNeck, deriveBodyAnchors, shoulderClip } from "./whiteBodyAnchor";
import type { LimbExtensionSegment, LimbTraceSection } from "./whiteLimbTrace";

type Point = [number, number, number];
const torso = "geometry:0:fixture:body";
const left = "geometry:0:fixture:left sleeve";
const right = "geometry:0:fixture:right sleeve";
const waist = "geometry:0:fixture:waist";

function figure({gap = false, invert = false, legs = false} = {}) {
  const voxels = new Map<string, {p: Point; id: string}>();
  const box = (id: string, min: Point, max: Point) => {
    for (let x = min[0]; x < max[0]; x++) for (let y = min[1]; y < max[1]; y++) for (let z = min[2]; z < max[2]; z++) {
      const p: Point = [x, y, z];
      voxels.set(p.join(), {p, id});
    }
  };
  if (legs) {
    box(torso, [-8,-4,8], [8,4,19]);
    box(waist, [-8,-4,19], [8,4,22]);
    box(left, [-7,0,0], [-3,3,8]);
    box(right, [3,0,0], [7,3,8]);
  } else {
    box(torso, [-4,-3,0], [4,3,8]);
    box(left, [-12,-2,4], [gap ? -5 : -4,2,7]);
    box(right, [4,-2,4], [12,2,7]);
  }
  const sides: [Point, Point[]][] = [
    [[1,0,0], [[1,0,0],[1,1,0],[1,1,1],[1,0,1]]],
    [[-1,0,0], [[0,0,0],[0,0,1],[0,1,1],[0,1,0]]],
    [[0,1,0], [[0,1,0],[0,1,1],[1,1,1],[1,1,0]]],
    [[0,-1,0], [[0,0,0],[1,0,0],[1,0,1],[0,0,1]]],
    [[0,0,1], [[0,0,1],[1,0,1],[1,1,1],[0,1,1]]],
    [[0,0,-1], [[0,0,0],[0,1,0],[1,1,0],[1,0,0]]],
  ];
  const vertices: number[] = [], faces: number[] = [];
  const groups = (legs ? [torso,left,right,waist] : [torso,left,right]).map(id =>
    ({id,name:id,source:null,faceIndices:[] as number[]}));
  const vertexIds = new Map<string, number>();
  const vertex = (p: number[]) => {
    const found = vertexIds.get(p.join());
    if (found !== undefined) return found;
    const id = vertices.length / 3;
    vertices.push(...(invert ? [p[0],-p[1],-p[2]] : p));
    vertexIds.set(p.join(), id);
    return id;
  };
  for (const {p,id} of voxels.values()) for (const [dir,corners] of sides) {
    if (voxels.has(p.map((x,i)=>x+dir[i]).join())) continue;
    const [a,b,c,d] = corners.map(q=>vertex(p.map((x,i)=>x+q[i])));
    groups.find(g=>g.id===id)!.faceIndices.push(faces.length/3,faces.length/3+1);
    faces.push(a,b,c,a,c,d);
  }
  const plan = legs ? {lower:waist,trunkCandidates:[torso],legTips:[left,right]} :
    {upper:torso,armTips:[left,right]};
  return {mesh:{vertices,faces},groups,plan:{...plan,tips:[left,right],exclude:[]}};
}

describe("surface body anchors", () => {
  it("measures shoulders on the same indexed torso and rotates the frames with the model", () => {
    const original = deriveBodyAnchors(figure());
    const rotated = deriveBodyAnchors(figure({invert:true}));
    expect(original).toHaveLength(2);
    expect(rotated).toHaveLength(original.length);
    for (const [i, anchor] of original.entries()) {
      expect(anchor.kind).toBe("shoulder");
      expect(anchor.root).toBe(torso);
      expect(rotated[i].center).toEqual([anchor.center[0],-anchor.center[1],-anchor.center[2]]);
      expect(Math.abs(anchor.axis[0])).toBeGreaterThan(.8);
      expect(rotated[i].axis[0]).toBeCloseTo(anchor.axis[0]);
    }
  });

  it("does not infer hips for upper-body geometry or split a clean sleeve", () => {
    const job = figure();
    expect(deriveBodyAnchors(job).some(anchor=>anchor.kind==="hip")).toBe(false);
    expect(anchoredLimbCandidates({...job,requested:[left,right]})).toEqual([]);
  });

  it("rejects disconnected, decorative, one-sided, and non-figure candidates", () => {
    expect(deriveBodyAnchors(figure({gap:true}))).toEqual([]);
    const job = figure();
    expect(deriveBodyAnchors({...job,plan:{...job.plan,uncertain:[right]}})).toEqual([]);
    expect(deriveBodyAnchors({...job,plan:{...job.plan,armTips:[left]}})).toEqual([]);
    expect(deriveBodyAnchors({...job,plan:{...job.plan,upper:undefined}})).toEqual([]);
  });

  it("clips a measured mixed tube approaching the shoulder and ignores remote cuts", () => {
    const [anchor] = deriveBodyAnchors(figure());
    const sections = (offsets: number[]) => offsets.map(d=>({
      center:anchor.center.map((x,i)=>x+d*anchor.axis[i]) as Point,axis:anchor.axis,radius:1,reach:1,
    }));
    const swept: LimbExtensionSegment = {
      parent:anchor.limb,seedFace:0,faceIndices:new Uint32Array([0]),sections:sections([4,3,2,1,0,-1]),
    };
    expect(shoulderClip(anchor,swept)).toEqual({center:anchor.center,axis:anchor.axis});
    expect(shoulderClip(anchor,{...swept,parent:"prop"})).toBeUndefined();
    expect(shoulderClip(anchor,{...swept,sections:sections([15,14,13,12])})).toBeUndefined();
    expect(shoulderClip(anchor,{...swept,sections:sections([-1,-2,-3,-4])})).toBeUndefined();
  });

  it("finds separate hip-side transitions but withholds a foot cut without support witnesses", () => {
    const job = figure({legs:true});
    const anchors = deriveBodyAnchors(job);
    expect(anchors).toHaveLength(2);
    expect(anchors.every(anchor=>anchor.kind==="hip" && anchor.root===torso &&
      anchor.distalGuide && anchor.center[2] > anchor.distalGuide.center[2])).toBe(true);
    expect(anchoredLimbCandidates({...job,requested:[left,right]})).toEqual([]);
  });

  it("selects an ankle neck only when short contour gaps have coherent geometry on both sides", () => {
    const radii = [8,7,6,4.5,4,undefined,4.2,4.8,5.8,6.2];
    const loops = radii.map((radius,i): LimbTraceSection[] => radius === undefined ? [] :
      [{center:[0,0,i],axis:[0,0,1],radius,reach:radius}]);
    const axis = new Vector3(0,0,1);
    expect(ankleNeck(loops,8,5,axis)?.center).toEqual([0,0,4]);
    expect(ankleNeck(loops.slice(0,6),8,5,axis)).toBeUndefined();
    expect(ankleNeck(loops,3,5,axis)).toBeUndefined();
    const misaligned = loops.map((row,i) => row.map(section => ({
      ...section,center:[i>=6 ? 8 : 0,0,i] as Point,
    })));
    expect(ankleNeck(misaligned,8,5,axis)).toBeUndefined();
  });
});
