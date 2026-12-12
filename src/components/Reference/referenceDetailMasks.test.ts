import { describe, expect, it } from "vitest";
import { modelDetailMasks, modelGuideHasFilledProfile, photoDetailCarriers, photoDetailMaterial } from "./referenceDetailMasks";
import { detailMaskBounds } from "./referenceDetailRegistration";

function raster(size: number, rgb: (x: number, y: number) => [number, number, number]) {
  const data = new Uint8ClampedArray(size * size * 4);
  for (let y = 0; y < size; y++)
    for (let x = 0; x < size; x++)
      data.set([...rgb(x, y), 255], (y * size + x) * 4);
  return { width: size, height: size, data };
}

describe("detail evidence masks", () => {
  it("requires a filled silhouette in both broad-side views of an isolated panel", () => {
    const model = raster(80, (x, y) =>
      x % 40 >= 4 && x % 40 < 36 && y >= 10 && y < 27 ? [205, 208, 210] : [52, 60, 70]);
    expect(modelGuideHasFilledProfile(model)).toBe(true);

    for (let y = 14; y < 23; y++) {
      for (const left of [49, 61]) {
        for (let x = left; x < left + 9; x++) model.data.set([52, 60, 70, 255], (y * 80 + x) * 4);
      }
    }
    expect(modelGuideHasFilledProfile(model)).toBe(false);
    expect(modelGuideHasFilledProfile(raster(80, () => [52, 60, 70]))).toBe(false);
  });

  it("finds the continuous shape of a reference component that contains separate paint", () => {
    const source = raster(80, (x, y) => x >= 9 && x < 70 && y >= 23 && y < 55
      ? x > 21 && x < 38 && y > 30 && y < 48 ? [243, 114, 24] : [33, 31, 30]
      : [221, 220, 222]);
    const model = raster(80, (x, y) => x >= 8 && x < 72 && y >= 20 && y < 56
      ? x === 20 && y > 24 && y < 53 ? [117, 117, 117] : [206, 207, 210]
      : [52, 60, 70]);
    const target = modelDetailMasks(model)!;
    expect(detailMaskBounds(target.carrier)).toEqual([8, 20, 72, 56]);
    expect(target.relief.pixels[31 * 80 + 19]).toBe(1);
    expect(target.relief.pixels[31 * 80 + 8]).toBe(0);
    const carriers = photoDetailCarriers(source, target.carrier);
    const shape = carriers.find(mask => detailMaskBounds(mask)?.join(",") === "9,23,70,55")!;
    expect(shape.pixels[37 * 80 + 28]).toBe(1);
    const paint = photoDetailMaterial(source, shape, "#F37218", [.36, .49])!;
    expect(detailMaskBounds(paint.mask)).toEqual([22, 31, 38, 48]);
    const shifted = photoDetailMaterial(source, shape, "#F37218", [21 / 79, 40 / 79])!;
    expect(shifted.sourcePoint[0]).toBe(23 / 79);
  });

  it("rejects a seed between two separate components and rejects an absent color", () => {
    const source = raster(80, (x, y) => y >= 27 && y <= 44 &&
      ((15 <= x && x <= 36) || (43 <= x && x <= 64)) ? [230, 102, 15] : [54, 59, 65]);
    const carrier = { width: 80, height: 80, pixels: new Uint8Array(80 * 80).fill(1) };
    expect(photoDetailMaterial(source, carrier, "#E6660F", [.5, .44])).toBeUndefined();
    expect(photoDetailMaterial(source, carrier, "#17C830", [.35, .44])).toBeUndefined();
  });
});
