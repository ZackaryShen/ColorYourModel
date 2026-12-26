import { expect, it } from "vitest";
import { buildLassoIndex, adjacentFaces } from "./lassoIndex";

it("keeps all incident faces in original order and does not cross a coincident shell", () => {
  const vertices = new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 3, 4, 5]);
  const faces = new Uint32Array([0, 1, 2, 0, 2, 3, 4, 3, 1]);
  const index = buildLassoIndex(vertices, faces);
  expect(Array.from(adjacentFaces(index, 0))).toEqual([0, 1]);
  expect(Array.from(adjacentFaces(index, 2))).toEqual([0, 1]);
  expect(Array.from(adjacentFaces(index, 4))).toEqual([2]);
  expect(adjacentFaces(index, 5).length).toBe(0);
  expect(index.normals[0]).toBeCloseTo(Math.SQRT1_2);
  expect(index.normals[2]).toBeCloseTo(Math.SQRT1_2);
  expect(Array.from(index.normals.slice(15))).toEqual([0, 0, 0]);
});

it("uses equal facet weights for snapping even when one triangle is much larger", () => {
  const index = buildLassoIndex([0, 0, 0, 100, 0, 0, 0, 1, 0, 0, 0, 1], [0, 1, 2, 0, 2, 3, 1, 1, 1]);
  expect(index.normals[0]).toBeCloseTo(index.normals[2]);
  expect(Array.from(adjacentFaces(index, 1))).toEqual([0, 2, 2, 2]);
  expect(index.normals.every(Number.isFinite)).toBe(true);
});
