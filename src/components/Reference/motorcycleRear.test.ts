import { expect, it } from "vitest";
import { rearProfile } from "./motorcycleRear";

function photo({ scale = 1, missing = false, skew = 0, lamp = 32, lights = true, transparent = false } = {}) {
  const width = 160 * scale,
    height = 130 * scale;
  const data = new Uint8ClampedArray(width * height * 4);
  for (let j = 0; j < height; j++)
    for (let i = 0; i < width; i++) {
      const x = i / scale,
        y = j / scale,
        k = 4 * (j * width + i);
      if (y >= 20 && y < 48 && Math.abs(x - 80) < 35) {
        if (y < lamp) data.set([230, 230, 230, 255], k);
        else if (y < lamp + 8) data.set([170, 30, 25, 255], k);
        else data.set([45, 45, 45, 255], k);
      }
      if (lights && y >= 30 && y < 40 && Math.abs(Math.abs(x - 80) - 50) < 5) data.set([220, 120, 20, 255], k);
      if (Math.hypot(x - 40, y - 100) <= 8 || (!missing && Math.hypot(x - 120, y - 100 - skew) <= 8))
        data.set([10, 10, 10, transparent ? 0 : 255], k);
    }
  return { data, width, height } as ImageData;
}

it("recovers the lamp stripe relative to the paired outlets at two image scales", () => {
  for (const scale of [1, 2])
    expect(rearProfile([photo({ scale })])).toEqual({ spacing: 1, start: 0.15, end: 0.25, indicators: true });
});
it("ignores a missing, transparent or tilted outlet and a missing light band", () => {
  for (const options of [{ missing: true }, { transparent: true }, { skew: 9 }, { lamp: 50 }])
    expect(rearProfile([photo(options)])).toBeNull();
  expect(rearProfile([])).toBeNull();
});
it("is stable under reordering and duplication and rejects inconsistent rear photos", () => {
  const a = photo(),
    b = photo({ lamp: 34, lights: false }),
    c = photo({ lamp: 37 });
  expect(rearProfile([a, b])).toEqual(rearProfile([b, a, b]));
  expect(rearProfile([a, b])?.indicators).toBe(false);
  expect(rearProfile([a, b, c])).toBeNull();
  expect(rearProfile([c, b, a])).toBeNull();
});
