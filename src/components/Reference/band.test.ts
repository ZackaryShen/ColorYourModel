import { describe, it, expect } from "vitest";
import { Vector3 } from "three";
import { fitBand, bandFramePoint, bandTemplate } from "./band";

describe("circular rim frame", () => {
  it("fits a tilted rim and locates its outer wall below the picked plane", () => {
    const f = fitBand([
      [0, 12, 0],
      [0, 2, 10],
      [0, -8, 0],
      [3, 12, 0],
    ]);
    expect(f.radius).toBeCloseTo(10);
    const local = bandFramePoint(f, new Vector3(3, 12, 0));
    expect(local.x).toBeCloseTo(10);
    expect(local.z).toBeCloseTo(-3);
    expect(bandTemplate(f.radius, 5, 30)).toContain("difference()");
  });
  it("rejects a degenerate rim, and a side marker in the rim plane", () => {
    expect(() =>
      fitBand([
        [0, 0, 0],
        [1, 0, 0],
        [2, 0, 0],
        [0, 1, 0],
      ]),
    ).toThrow();
    expect(() =>
      fitBand([
        [0, 1, 0],
        [1, 0, 0],
        [-1, 0, 0],
        [0, -1, 0],
      ]),
    ).toThrow();
  });
});
