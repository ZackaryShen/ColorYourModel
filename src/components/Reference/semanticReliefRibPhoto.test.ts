import { expect, test } from "vitest";
import { verifySemanticReliefRibPhotoEvidence, type RibPhotoOptions } from "./semanticReliefRibPhoto";

const frame: RibPhotoOptions["frame"] = { upper: [.5, .39], lower: [.5, .64] };
const left: RibPhotoOptions = { frame, parity: "direct", side: "left", hint: [.26, .53] };
const right: RibPhotoOptions = { frame, parity: "direct", side: "right", hint: [.74, .53] };

function photo({ hideLeft = false, lines = 7 } = {}) {
  const width = 180, height = 180;
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const outward = Math.abs(x - width / 2);
    const coordinate = y + .32 * outward - 67;
    const streak = Math.floor(coordinate / 8);
    const phase = coordinate % 8;
    const band = outward > 21 && outward < 59 && streak >= 0 && streak < lines && !(hideLeft && x < width / 2);
    const value = band ? Math.round(105 + 115 * Math.max(0, Math.cos((phase - 3.3) * Math.PI / 4))) : 143;
    data.set([value, value, value, 255], (y * width + x) * 4);
  }
  return { width, height, data };
}

test("finds a lit material point within each repeated bank", () => {
  const raw = photo();
  for (const input of [left, right]) {
    const evidence = verifySemanticReliefRibPhotoEvidence(raw, input);
    expect(evidence?.lineCount).toBeGreaterThanOrEqual(4);
    if (!evidence) continue;
    const x = Math.round(evidence.point[0] * (raw.width - 1));
    const y = Math.round(evidence.point[1] * (raw.height - 1));
    expect(x < 90).toBe(input.side === "left");
    expect(raw.data[(y * raw.width + x) * 4]).toBeGreaterThan(170);
  }
});

test("requires a directly identified photo and a nearby hint", () => {
  const raw = photo();
  expect(verifySemanticReliefRibPhotoEvidence(raw, { ...left, parity: "reflected" })).toBeNull();
  expect(verifySemanticReliefRibPhotoEvidence(raw, { ...left, parity: "unknown" })).toBeNull();
  expect(verifySemanticReliefRibPhotoEvidence(raw, { ...left, hint: right.hint })).toBeNull();
  expect(verifySemanticReliefRibPhotoEvidence(raw, { ...left, hint: [.11, .80] })).toBeNull();
});

test("does not infer a hidden bank or promote one line to a bank", () => {
  expect(verifySemanticReliefRibPhotoEvidence(photo({ hideLeft: true }), left)).toBeNull();
  expect(verifySemanticReliefRibPhotoEvidence(photo({ hideLeft: true }), right)).not.toBeNull();
  expect(verifySemanticReliefRibPhotoEvidence(photo({ lines: 1 }), left)).toBeNull();
});
