import { it, expect } from "vitest";
import { shallowSeam } from "./geometrySeam";
import type { GeometryClass } from "./geometryClasses";

function patch(faceIndices: number[]): GeometryClass {
  return { members:[{id:"panel",name:"panel",faceIndices,source:null}],
    name:"panel", evidence:{image:1,point:[0,0]},numbers:[1] };
}

it("distinguishes continuous skin from a fold or a single shared edge", () => {
  const vertices = [0,0,0, 0,1,0, 0,2,0, -1,1,0, 1,1,0];
  const mesh = {vertices,faces:[0,1,3,1,2,3,1,0,4,2,1,4]};
  expect(shallowSeam(mesh,patch([0,1]),patch([2,3]))).toBe(true);
  expect(shallowSeam(mesh,patch([0,1]),patch([2]))).toBe(false);
  vertices[14]=2;
  expect(shallowSeam(mesh,patch([0,1]),patch([2,3]))).toBe(false);
});
