// @vitest-environment node
import { it, expect } from "vitest";
import { createOpenSCAD } from "openscad-wasm";
import { figureLabels, figurePoints, spacing } from "./figure";
import { figureEnvelope } from "./figureEnvelope";

it("keeps dots inside the silhouette and off empty space", () => {
  const firstHit = new Int32Array(128 * 96).fill(-1);
  for (let y = 20; y < 93; y++) firstHit.fill(12, y * 128 + 12, y * 128 + 105);
  const dots = figurePoints({ firstHit, width: 128, height: 96 });
  expect(dots.length).toBeGreaterThan(2);
  for (const [i, p] of dots.entries()) {
    expect(p.face).toBe(12);
    expect(p.x).toBeGreaterThan(12);
    for (const q of dots.slice(i + 1))
      expect(Math.hypot(p.x - q.x, p.y - q.y)).toBeGreaterThanOrEqual(spacing);
  }
});
it("rejects unsupported figures and leaves missing, ambiguous and foreign labels unset", () => {
  const answer = {
    layout: "fragments",
    evidence: ["pose", "wing"],
    regions: { wing: [1, 3, 4, 0, 99], arm: [3, 3], hand: [3, 4], unknown: [2] },
  };
  expect(figureLabels(answer, 5)).toEqual({ labels: ["wing", null, null, null, null], conflicts: 2 });
  expect(figureLabels({ ...answer, evidence: ["pose", "pose"] }, 2).labels).toEqual([
    null,
    null,
  ]);
  expect(figureLabels({ ...answer, layout: "reject" }, 2).labels).toEqual([
    null,
    null,
  ]);
});
it("measures a shallower depth than lateral reach from OpenSCAD", async () => {
  const profile = await figureEnvelope(async (src) => {
    const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
    return scad.renderToStl(src);
  });
  expect(profile[0][0]).toBe(0);
  expect(profile[0][1]).toBeGreaterThan(0.9);
  expect(profile[profile.length - 1][0]).toBeLessThan(0.71);
});
