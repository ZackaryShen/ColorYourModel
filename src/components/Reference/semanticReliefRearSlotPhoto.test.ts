import { afterEach, expect, test, vi } from "vitest";
import type { Point } from "./referenceGeometry";
import type { VerifyCavitySource } from "./semanticReliefCavityPhoto";
import { findRearSlotPhotoEvidence, verifyRearSlotOptics } from "./semanticReliefRearSlotPhoto";

const options = { hint: [.52, .47] as Point, panel: [.51, .65] as Point };
const dataUrl = "data:image/png;base64,fixture";

function photo(luminance: (y: number) => number) {
  const width = 600, height = 600;
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) {
    const luma = luminance(y / (height - 1));
    for (let x = 0; x < width; x++) data.set([luma, luma, luma, 255], 4 * (y * width + x));
  }
  return { data, width, height };
}

function useImage(pixels: ReturnType<typeof photo>) {
  vi.stubGlobal("Image", class {
    src = "";
    naturalWidth = pixels.width;
    naturalHeight = pixels.height;
    async decode() {}
  });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => ({
    drawImage: vi.fn(),
    getImageData: () => pixels,
  }) as unknown as CanvasRenderingContext2D);
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("finds the signed trough past the rough point on an adjoining plane", () => {
  const point = verifyRearSlotOptics(photo(y => Math.abs(y - .5) < .007 ? 127 : 197), options);
  expect(point?.[0]).toBe(.52);
  expect(point?.[1]).toBeGreaterThan(.493);
  expect(point?.[1]).toBeLessThan(.507);
});

test("rejects a brightness step, a very dark line and competing equally supported troughs", () => {
  expect(verifyRearSlotOptics(photo(y => y < .5 ? 198 : 128), options)).toBeNull();
  expect(verifyRearSlotOptics(photo(y => Math.abs(y - .5) < .007 ? 58 : 197), options)).toBeNull();
  expect(verifyRearSlotOptics(photo(y =>
    Math.abs(y - .481) < .006 || Math.abs(y - .522) < .006 ? 127 : 197), options)).toBeNull();
});

test("searches above two opposite banks for one signed trough when a slot point is absent", () => {
  const ribs = { left: [.31, .58] as Point, right: [.69, .59] as Point };
  const context = { ribs, panel: [.565, .648] as Point };
  const trough = photo(y => Math.abs(y - .5) < .007 ? 127 : 197);
  const measured = verifyRearSlotOptics(trough, context);
  expect(measured?.[0]).toEqual(.5);
  expect(measured?.[1]).toBeGreaterThan(.493);
  expect(measured?.[1]).toBeLessThan(.507);
  expect(verifyRearSlotOptics(trough, { ...context, ribs: { left: ribs.right, right: ribs.left } })).toBeNull();
  expect(verifyRearSlotOptics(trough, { ...context, panel: [.75, .65] })).toBeNull();
  const competing = photo(y => Math.abs(y - .48) < .007 || Math.abs(y - .53) < .007 ? 127 : 197);
  expect(verifyRearSlotOptics(competing, context)).toBeNull();
});

test("authenticates the measured point and its fixed neighborhood against the original upload", async () => {
  useImage(photo(y => Math.abs(y - .5) < .007 ? 127 : 197));
  const verify = vi.fn<VerifyCavitySource>(async () => true);
  const evidence = await findRearSlotPhotoEvidence(dataUrl, options, verify);
  expect(evidence).not.toBeNull();
  const [upload, { size: [width, height], mask, point }] = verify.mock.calls[0];
  expect(upload).toBe(dataUrl);
  expect(point).toEqual(evidence?.point);
  const bit = (x: number, y: number) => atob(mask).charCodeAt((y * width + x) >> 3) & (1 << ((y * width + x) & 7));
  const x = Math.round(point[0] * (width - 1));
  const y = Math.round(point[1] * (height - 1));
  expect(bit(x, y)).toBeTruthy();
  expect(bit(x + 44, y + 11)).toBeTruthy();
  expect(bit(x + 65, y)).toBeFalsy();
  expect(bit(x, y + 15)).toBeFalsy();
  verify.mockResolvedValueOnce(false);
  await expect(findRearSlotPhotoEvidence(dataUrl, options, verify)).resolves.toBeNull();
});
