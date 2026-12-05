import { expect, it } from "vitest";
import { fitIsolatedMarking } from "./isolatedMarking";
import type { Point } from "./referenceGeometry";

it("fits a bounded island and rejects a cheek extending through the search margin", async () => {
  const center: Point = [0.5, 0.5];
  const ring = (r: number): Point[] => Array.from({ length: 48 }, (_, i) => {
    const angle = 2 * Math.PI * (i + 0.25) / 48;
    return [center[0] + r * Math.cos(angle), center[1] + r * Math.sin(angle)];
  });
  const all = Array.from({ length: 96 }, (_, i) => i), seed = all.slice(0, 48);
  const projected = ring(0.11).concat(ring(0.14));
  const propose = () => fitIsolatedMarking(ring(0.11), seed, center,
    () => all, id => projected[id]);
  expect((await propose())?.faceIndices).toEqual(all);
  projected[95] = [0.79, 0.5];
  expect(await propose()).toBeNull();
});
