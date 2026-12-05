import { describe, it, expect } from "vitest";
import {
  placePair,
  placeWithTip,
  seedCandidates,
  selectCandidates,
} from "./referencePlacement";
import type { LockedView } from "./ReferenceViewport";
import type { VisionPatch } from "./vision";
const view: LockedView = {
  image: "",
  project: (p) => [p[0], p[1]],
  pickFace: (p) => (p[0] === 0 ? null : 0),
  select: () => [0],
};
function patch(
  side: VisionPatch["side"],
  x: number,
  tx: number | null,
): VisionPatch {
  return {
    side,
    contour: [
      [x - 0.02, 0.47],
      [x + 0.02, 0.47],
      [x, 0.53],
    ],
    referenceAnchor: [x, 0.5],
    targetAnchor: tx === null ? null : [tx, 0.4],
    reason: "",
  };
}
describe("candidate placement", () => {
  it("fits eye spacing of the target without reshaping a previously edited side", () => {
    const items = seedCandidates(
      [patch("left", 0.65, 0.8), patch("right", 0.35, 0.2)],
      [],
      view,
    );
    const [a, b] = placePair(items, 1);
    expect(a.contour[1][0]).toBeCloseTo(0.84);
    expect(b.contour[0][0]).toBeCloseTo(0.16);
    const modified = {
      ...a,
      contour: [
        [0.64, 0.52],
        [0.68, 0.51],
        [0.64, 0.53],
      ] as [number, number][],
    };
    expect(placePair([modified, b], 1)[0]).toBe(modified);
  });
  it("requires a scale pick for a lone eye and never invents the obscured side", () => {
    const [single] = seedCandidates([patch("left", 0.65, 0.8)], [], view);
    expect(placePair([single], 1)[0].contour).toEqual([]);
    const set = placeWithTip(single, [0.85, 0.5], 1);
    expect(set.contour.length).toBe(3);
    expect(selectCandidates([set], view)).toHaveLength(1);
  });
  it("discards anchors outside the target silhouette", () => {
    expect(
      seedCandidates([patch("left", 0.7, 0)], [], view)[0].target,
    ).toBeNull();
  });
  it("keeps an unreadable side disabled while its counterpart can proceed", () => {
    const obscured = { ...patch("left", 0.7, 0.75), contour: [] };
    const result = placePair(
      seedCandidates([obscured, patch("right", 0.3, 0.25)], [], view),
      1,
    );
    expect(result[0].accepted).toBe(false);
    expect(result[0].contour).toEqual([]);
    expect(result[1].contour.length).toBe(3);
  });
});

it("retains a coherent visible AI pair when geometric evidence points to the forehead", () => {
  const evidence = [0.35, 0.65].map((x) => ({
    semantic: "globe", center: [x, 0.25, 0] as [number, number, number],
    confidence: 0.9, faceIndices: [0],
  }));
  const [left, right] = seedCandidates(
    [patch("left", 0.65, 0.65), patch("right", 0.35, 0.35)], evidence, view,
  );
  expect(left.target).toEqual([0.65, 0.4]);
  expect(right.target).toEqual([0.35, 0.4]);
  expect(left.excluded.size).toBe(0);
});

it("asks for placement when anatomical anchors on the near-frontal target cross", () => {
  const result = seedCandidates([patch("left", 0.7, 0.3), patch("right", 0.3, 0.7)], [], view);
  expect(result.map(c => c.target)).toEqual([null, null]);
  expect(result.every(c => c.accepted)).toBe(true);
});

it("keeps outlines editable when a plausible visual pair lands on smooth cheeks", () => {
  const items = seedCandidates([patch("left", 0.65, 0.62), patch("right", 0.35, 0.38)],
    [], { ...view, hasEyeRelief: () => false }, false);
  expect(items.map(c => c.target)).toEqual([null, null]);
  expect(items.every(c => c.accepted)).toBe(true);
  const manual = items.map(c => ({ ...c, target: c.source.referenceAnchor }));
  expect(placePair(manual, 1).every(c => c.contour.length >= 3)).toBe(true);
});
