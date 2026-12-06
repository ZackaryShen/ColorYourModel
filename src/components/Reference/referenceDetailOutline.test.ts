import { describe, expect, it } from "vitest";
import { inside, isSimple } from "./referenceGeometry";
import type { DetailMask } from "./referenceDetailRegistration";
import { traceReferenceDetailOutline } from "./referenceDetailOutline";

function mask(width: number, height: number, contains: (x: number, y: number) => boolean): DetailMask {
  return {
    width,
    height,
    pixels: Uint8Array.from({ length: width * height }, (_, index) =>
      Number(contains(index % width + 0.5, Math.floor(index / width) + 0.5))),
  };
}

function measures(raster: DetailMask, contour: [number, number][]) {
  let missing = 0;
  let extra = 0;
  let total = 0;
  raster.pixels.forEach((value, index) => {
    const drawn = inside([(index % raster.width + 0.5) / raster.width,
      (Math.floor(index / raster.width) + 0.5) / raster.height], contour);
    total += Number(Boolean(value));
    missing += Number(Boolean(value) && !drawn);
    extra += Number(!value && drawn);
  });
  return { missing, extra, total };
}

describe("reference detail outline", () => {
  it("preserves an open crescent cutout and places its anchor on the actual material", () => {
    const crescent = mask(103, 94, (x, y) =>
      Math.hypot(x - 47, y - 50) < 34 && Math.hypot(x - 63, y - 44) > 29);
    const result = traceReferenceDetailOutline(crescent);
    expect(result).not.toBeNull();
    expect(isSimple(result!.contour)).toBe(true);
    expect(result!.contour.length).toBeLessThanOrEqual(96);
    expect(result!.contour.every(([x, y]) => x >= 0 && y >= 0 && x <= 1 && y <= 1)).toBe(true);
    expect(inside([59 / 103, 45 / 94], result!.contour)).toBe(false);
    expect(inside(result!.anchor, result!.contour)).toBe(true);
    const [anchorX, anchorY] = [Math.floor(result!.anchor[0] * 103), Math.floor(result!.anchor[1] * 94)];
    expect(crescent.pixels[anchorY * 103 + anchorX]).toBe(1);
    const { missing, extra, total } = measures(crescent, result!.contour);
    expect((missing + extra) / total).toBeLessThan(0.04);
  });

  it("rejects a meaningful enclosed hole that one simple polygon cannot preserve", () => {
    const ring = mask(64, 64, (x, y) => {
      const radius = Math.hypot(x - 32, y - 32);
      return radius < 23 && radius > 9;
    });
    expect(traceReferenceDetailOutline(ring)).toBeNull();
  });

  it("rejects a second substantial component and ignores a single stray pixel", () => {
    const box = (x: number, y: number) => x > 4 && x < 30 && y > 5 && y < 32;
    const two = mask(66, 40, (x, y) => box(x, y) || (x > 35 && x < 59 && y > 7 && y < 32));
    expect(traceReferenceDetailOutline(two)).toBeNull();

    const single = mask(66, 40, (x, y) => box(x, y) || (x < 1 && y < 1));
    const result = traceReferenceDetailOutline(single);
    expect(result).not.toBeNull();
    expect(inside([0.5 / 66, 0.5 / 40], result!.contour)).toBe(false);
  });

  it("represents a region clipped at the image border and ignores subpixel-scale holes", () => {
    const clipped = mask(70, 51, (x, y) => x < 47 && y < 42 && !(x > 13 && x < 14 && y > 20 && y < 21));
    const result = traceReferenceDetailOutline(clipped);
    expect(result).not.toBeNull();
    expect(result!.contour.some(([x, y]) => x === 0 || y === 0)).toBe(true);
    expect(inside(result!.anchor, result!.contour)).toBe(true);
  });

  it("declines a contour when fitting it to the editor budget would sweep across many deep notches", () => {
    const comb = mask(480, 96, (x, y) => x > 8 && x < 472 &&
      ((y > 70 && y < 88) || (y > 10 && y < 74 && Math.floor((x - 8) / 3) % 2 === 0)));
    expect(traceReferenceDetailOutline(comb)).toBeNull();
  });

  it("rejects empty or malformed masks and a stroke too thin for a stable anchor", () => {
    expect(traceReferenceDetailOutline(mask(16, 16, () => false))).toBeNull();
    expect(traceReferenceDetailOutline({ width: 5, height: 5, pixels: new Uint8Array(20) })).toBeNull();
    expect(traceReferenceDetailOutline(mask(84, 32, (_x, y) => y > 16 && y < 17))).toBeNull();
  });
});
