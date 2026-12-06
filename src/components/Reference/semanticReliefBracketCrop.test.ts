import { afterEach, expect, test, vi } from "vitest";
import { cropBoundBracketSource } from "./semanticReliefBracketCrop";
import type { BracketReliefSource } from "./semanticReliefBracket";

const source: BracketReliefSource = {
  image: 1,
  point: [.4, .62],
  size: [650, 475],
  bounds: [90, 265, 250, 72],
  bits: new Uint8Array(),
};

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function browserImage(width: number, height: number, draw = vi.fn()) {
  vi.stubGlobal("Image", class {
    src = "";
    naturalWidth = width;
    naturalHeight = height;
    async decode() {}
  });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ drawImage: draw } as unknown as CanvasRenderingContext2D);
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/jpeg;base64,cropped");
  return draw;
}

test("round-trips source coordinates through the pixels actually exported", async () => {
  const draw = browserImage(1001, 733);
  const crop = await cropBoundBracketSource("data:image/jpeg;base64,original", source);
  expect(crop?.dataUrl).toBe("data:image/jpeg;base64,cropped");
  expect(draw).toHaveBeenCalledWith(expect.anything(), 139, 359, 385, 161, 0, 0, 385, 161);
  const inCrop = crop!.intoCrop(source.point)!;
  const restored = crop!.intoOriginal(inCrop)!;
  expect(restored[0]).toBeCloseTo(source.point[0], 14);
  expect(restored[1]).toBeCloseTo(source.point[1], 14);
  expect(crop!.intoOriginal([0, 1])).toEqual([139 / 1001, 520 / 733]);
  expect(crop!.intoCrop([.4, .9])).toBeNull();
  expect(crop!.intoOriginal([.5, 1.01])).toBeNull();
});

test("clips context at the image edge and rejects a crop that rounds to no pixels", async () => {
  const draw = browserImage(100, 100);
  const data = "data:image/jpeg;base64,original";
  const crop = await cropBoundBracketSource(data, { ...source, size: [100, 100], bounds: [7, 5, 41, 40] });
  expect(crop).not.toBeNull();
  expect(draw).toHaveBeenCalledWith(expect.anything(), 7, 0, 41, 45, 0, 0, 41, 45);
  browserImage(8, 8);
  expect(await cropBoundBracketSource(data, { ...source, size: [100, 100], bounds: [7, 5, 1, 40] })).toBeNull();
});
