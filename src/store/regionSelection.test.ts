import { expect, it } from "vitest";
import { useAppStore } from "./appStore";
import { selectRegion } from "./regionSelection";

it("appends from the inspector, removes the anchor and deselects the last explicit pick", () => {
  useAppStore.setState({ viewSelectedRegions: [9], mergePicked: [], selectedSegment: null });
  selectRegion(3, "replace");
  expect(selectRegion(5, "additive")).toEqual([3, 5]);
  expect(selectRegion(3, "additive")).toEqual([5]);
  expect(useAppStore.getState()).toMatchObject({ selectedSegment: 5, viewSelectedRegions: [], mergePicked: [5] });
  selectRegion(5, "additive");
  expect(useAppStore.getState()).toMatchObject({ selectedSegment: null, viewSelectedRegions: [], mergePicked: [] });
});

it("uses one active set for command picks, painting and plain row clicks", () => {
  selectRegion(1, "replace");
  selectRegion(2, "additive");
  selectRegion(8, "replace");
  expect(useAppStore.getState()).toMatchObject({ selectedSegment: 8, mergePicked: [8], viewSelectedRegions: [] });
  selectRegion(8, "row");
  expect(useAppStore.getState()).toMatchObject({ selectedSegment: null, mergePicked: [] });
  selectRegion(0, "additive");
  expect(useAppStore.getState()).toMatchObject({ selectedSegment: 0, mergePicked: [0] });
  selectRegion(null, "replace");
  expect(useAppStore.getState()).toMatchObject({ selectedSegment: null, mergePicked: [] });
});
