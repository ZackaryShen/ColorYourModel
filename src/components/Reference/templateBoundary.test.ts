import { expect, it } from "vitest";
import { growTemplate } from "./templateBoundary";

it("extends a template over shared edges, stopping at folds, isolated vertices and the permitted band", () => {
  const mesh = {
    vertices: [0,0,0, 1,0,0, 0,1,0, 1,1,0, 2,0,0, 1,1,1, -1,2,0, 0,2,0],
    faces: [0,1,2, 2,1,3, 3,1,4, 3,4,5, 2,7,6],
  };
  expect(growTemplate(mesh, [0], [4,3,2,1])).toEqual(new Set([1,2]));
  expect(growTemplate(mesh, [0], [4,3,2])).toEqual(new Set());
  expect(growTemplate({ ...mesh, faces: [...mesh.faces, 2,1,5] }, [0], [1,2,3,4,5])).toEqual(new Set());
});
