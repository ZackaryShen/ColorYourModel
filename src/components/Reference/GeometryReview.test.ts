import { act, renderHook } from "@testing-library/react";
import { expect, it } from "vitest";
import { useGeometryReview } from "./GeometryReview";
import type { GeometryClass } from "./geometryClasses";

it("leaves disputed names pending until chosen, without joining or retaining stale faces", () => {
  const ranges = [{ firstFace: 0, endFace: 4 }];
  const { result } = renderHook(() => useGeometryReview([], ranges, true));
  act(() => result.current.setLabels([1,1,2,2]));
  const conflict: GeometryClass = {
    name: "后摇臂", numbers: [4], members: [result.current.eligible[0]],
    evidence: { image: 1, point: [.7,.6] },
    other: { image: 2, name: "后轮毂", point: [.6,.5], previous: true },
  };
  act(() => result.current.setClassification({ guide: "", classes: [], conflicts: [conflict] }));
  expect(result.current.selected).toEqual([]);
  for (const [choice, name] of [["other", "后轮毂"], ["current", "后摇臂"]]) {
    act(() => result.current.setChoices(new Map([[conflict, choice]])));
    expect(result.current.selected).toMatchObject([{ name, faceIndices: [0,1] }]);
    expect(result.current.approved.size).toBe(0);
  }
  act(() => result.current.setUseNames(false));
  expect(result.current.selected).toEqual([]);
  act(() => {
    result.current.setUseNames(true);
    result.current.setLabels([1,2,1,2]);
  });
  expect(result.current.selected).toEqual([]);
  expect(result.current.conflicts).toEqual([]);
});

it("keeps the saddle halves selectable apart from unnamed CYM groups and ignores stale fits", () => {
  const ranges = [{firstFace:0,endFace:3},{firstFace:3,endFace:6}];
  const { result } = renderHook(() => useGeometryReview([], ranges, true));
  act(() => result.current.setLabels([1,2,2,3,3,3], {saddle:[[0,1],[4,5]]}));
  expect(result.current.selected?.map(g => g.faceIndices)).toEqual([[0,1],[4,5]]);
  expect(result.current.remaining.map(g => g.faceIndices)).toEqual([[2],[3]]);
  act(() => result.current.pick(0));
  act(() => result.current.setPending(true));
  expect(result.current.selected?.flatMap(g => g.faceIndices).sort()).toEqual([2,3,4,5]);
  act(() => result.current.setLabels([1,2,2,3,3,3]));
  expect(result.current.groups.some(g => g.name.includes("座垫"))).toBe(false);
});
