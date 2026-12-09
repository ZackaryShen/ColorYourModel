import { expect, test } from "vitest";
import { verifyCavitySideSeam } from "./semanticReliefCavityPhoto";

function fixture(flat = false, uneven = false) {
  const width = 180, height = 140;
  const data = new Uint8ClampedArray(width * height * 4);
  const sideMask = new Uint8Array(width * height);
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const i = y * width + x;
    const distance = Math.abs(x - (92 + .025 * y));
    const edgeShade = uneven && y >= 84 && y <= 96 ? 35 * Math.max(0, 1 - distance / 8) : 0;
    const stripe = flat ? 140 : uneven ? Math.min(153, 103 + 1.4 * distance) - edgeShade
      : Math.min(153, 65 + 3 * distance);
    data.set([stripe + 34, stripe, Math.round(.1 * stripe), 255], 4 * i);
    if (y >= 35 && y < 107 && x >= 70 && x < 133) sideMask[i] = 1;
  }
  return { photo: { data, width, height }, sideMask };
}

test("selects a point inside the correct projected side past a sustained optical seam", () => {
  const { photo, sideMask } = fixture();
  const proof = verifyCavitySideSeam(photo, sideMask, "right");
  expect(proof?.point[0]).toBeGreaterThan(.56);
  expect(proof?.point[0]).toBeLessThan(.70);
});

test("rejects both a filled surface and a grazing mask with no connected interior", () => {
  const { photo, sideMask } = fixture(true);
  expect(verifyCavitySideSeam(photo, sideMask, "right")).toBeNull();
  const clear = fixture();
  const grazing = clear.sideMask.map((value, i) => value && i % clear.photo.width === 70 ? 1 : 0);
  expect(verifyCavitySideSeam(clear.photo, grazing, "right")).toBeNull();
});

test("keeps the source witness central when a stronger shadow crosses one end of the seam", () => {
  const { photo, sideMask } = fixture(false, true);
  const proof = verifyCavitySideSeam(photo, sideMask, "right");
  expect(proof?.point[1]).toBeGreaterThan(.44);
  expect(proof?.point[1]).toBeLessThan(.58);
});
