import { describe, expect, it } from "vitest";
import {
  mapDetailPoint,
  measureDetailEdgeSupport,
  projectReferenceDetail,
  registerDetailSilhouettes,
  type DetailMask,
} from "./referenceDetailRegistration";

function raster(
  width: number,
  height: number,
  include: (x: number, y: number) => boolean,
): DetailMask {
  const pixels = new Uint8Array(width * height);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      pixels[y * width + x] = Number(include((x + 0.5) / width, (y + 0.5) / height));
    }
  }
  return { width, height, pixels };
}

function carrier(x: number, y: number) {
  if (x < 0.12 || x > 0.88 || y < 0.19 || y > 0.79) return false;
  if (x > 0.43 && x < 0.57 && y < 0.36) return false;
  return y < (x < 0.42 ? 0.67 + (x - 0.25) * 0.45 : 0.77 - (x - 0.65) * 0.38);
}

function material(x: number, y: number) {
  return (x - 0.27) ** 2 / 0.072 ** 2 + (y - 0.52) ** 2 / 0.11 ** 2 < 1;
}

function overlap(a: DetailMask, b: DetailMask) {
  let shared = 0;
  let union = 0;
  for (let i = 0; i < a.pixels.length; i++) {
    shared += Number(a.pixels[i] !== 0 && b.pixels[i] !== 0);
    union += Number(a.pixels[i] !== 0 || b.pixels[i] !== 0);
  }
  return shared / union;
}

describe("reference detail registration", () => {
  it("aligns different image coordinates and transfers a local material region", () => {
    const targetToSource = (x: number, y: number) => {
      const depth = 0.92 + 0.21 * x;
      return [(0.86 * x + 0.06 * y + 0.06) / depth,
        (-0.08 * x + 0.95 * y + 0.07) / depth] as const;
    };
    const source = raster(132, 100, carrier);
    const target = raster(164, 116, (x, y) => carrier(...targetToSource(x, y)));
    const paint = raster(source.width, source.height, material);
    const expected = raster(target.width, target.height, (x, y) => material(...targetToSource(x, y)));

    const fit = registerDetailSilhouettes(source, target);
    expect(fit).not.toBeNull();
    expect(fit!.silhouetteIoU).toBeGreaterThan(0.91);
    expect(fit!.silhouetteIoU).toBeGreaterThan(fit!.initialSilhouetteIoU);
    expect(overlap(projectReferenceDetail(paint, target, fit!)!, expected)).toBeGreaterThan(0.83);
    expect(mapDetailPoint(JSON.parse(JSON.stringify(fit)), [0.29, 0.53])[1])
      .toBeCloseTo(targetToSource(0.29, 0.53)[1], 1);
  });

  it("requires interior relief even when the back of a part shares its silhouette", () => {
    const target = raster(128, 92, carrier);
    const paint = raster(128, 92, material);
    const fit = registerDetailSilhouettes(target, target)!;
    const projected = projectReferenceDetail(paint, target, fit)!;
    const relief = raster(128, 92, (x, y) => material(x, y) &&
      (!material(x + 1 / 128, y) || !material(x - 1 / 128, y) ||
        !material(x, y + 1 / 92) || !material(x, y - 1 / 92)));
    const reverse = raster(128, 92, () => false);

    expect(fit.silhouetteIoU).toBe(1);
    expect(measureDetailEdgeSupport(target, relief, projected)?.boundaryPixels).toBeGreaterThan(30);
    expect(measureDetailEdgeSupport(target, relief, projected)?.supportedFraction).toBeGreaterThan(0.95);
    expect(measureDetailEdgeSupport(target, reverse, projected)?.supportedFraction).toBe(0);
  });

  it("matches a similar carrier better than an unrelated silhouette", () => {
    const target = raster(91, 92, carrier);
    const circle = raster(91, 92, (x, y) => (x - 0.5) ** 2 + (y - 0.5) ** 2 < 0.22 ** 2);
    expect(registerDetailSilhouettes(target, target)?.silhouetteIoU).toBe(1);
    expect(registerDetailSilhouettes(circle, target)?.silhouetteIoU).toBeLessThan(0.88);
  });

  it("declines invalid or empty masks and honors cancellation", () => {
    const valid = raster(64, 56, carrier);
    const empty = raster(64, 56, () => false);
    const malformed = { ...valid, pixels: new Uint8Array(1) };

    expect(registerDetailSilhouettes(valid, empty)).toBeNull();
    expect(registerDetailSilhouettes(malformed, valid)).toBeNull();
    expect(registerDetailSilhouettes(valid, valid, () => false)).toBeNull();
    expect(measureDetailEdgeSupport(valid, empty, malformed)).toBeNull();
  });
});
