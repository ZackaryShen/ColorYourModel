import { it, expect } from "vitest";
import { unsupportedIslands } from "./whiteSeedReview";

// A strip of seven triangles. The last two are separated from the other
// negatives by the positive middle strip.
const f = Uint32Array.from([0,1,2, 2,1,3, 2,3,4, 4,3,5, 4,5,6, 6,5,7, 6,7,8]);
const parent = [0,1,2,3,4,5,6];
const selected = [2,3,4];
const first = {view:"front", positive:[2], negative:[0,5,6]};
const second = {view:"side", positive:[4], negative:[1]};

it("withdraws a one-view island even if it received several marks", () => {
  expect(unsupportedIslands(9, f, parent, selected, [first,second])).toEqual(new Set([5,6]));
  expect(unsupportedIslands(9, f, parent, selected, [first,{...second,negative:[1,6]}])).toEqual(new Set());
});

it("rejects a side made only of unsupported islands and rejects wrong-side votes", () => {
  expect(unsupportedIslands(9, f, parent, selected, [first,first])).toBeUndefined();
  expect(unsupportedIslands(9, f, parent, selected, [first,{...second,negative:[3]}])).toBeUndefined();
  expect(unsupportedIslands(9, f, parent, selected, [{...first,negative:[5]},second])).toBeUndefined();
});

it("never treats section terminals as independent observations", () => {
  const views = [{...first, negative: [0]}, second];
  const check = (positive: number[], negative: number[]) =>
    unsupportedIslands(9, f, parent, selected, views, {positive, negative});
  expect(check([3], [1])).toEqual(new Set());
  expect(check([3], [5])).toBeUndefined(); // unobserved negative island
  expect(check([1], [0])).toBeUndefined(); // wrong side
});
