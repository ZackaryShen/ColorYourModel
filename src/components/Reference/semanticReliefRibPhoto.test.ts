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

test("accepts a displaced hint only when seven measured lines support the same bank", () => {
  const dense = photo({ lines: 4 });
  const sparse = photo({ lines: 3 });
  const span = frame.lower[1] - frame.upper[1];
  const displaced: RibPhotoOptions = { ...left, hint: [.45, .52] };
  const evidence = verifySemanticReliefRibPhotoEvidence(dense, displaced);
  expect(evidence?.lineCount).toBe(7);
  if (!evidence) return;
  const distance = Math.hypot(evidence.point[0] - displaced.hint[0], evidence.point[1] - displaced.hint[1]);
  expect(distance).toBeGreaterThan(.42 * span);
  expect(distance).toBeLessThanOrEqual(.82 * span);
  expect(verifySemanticReliefRibPhotoEvidence(dense, { ...left, hint: [.56, .52] })).toBeNull();
  expect(verifySemanticReliefRibPhotoEvidence(sparse, { ...left, hint: [.36, .52] })?.lineCount).toBe(5);
  expect(verifySemanticReliefRibPhotoEvidence(sparse, displaced)).toBeNull();
});

test("keeps a reliable nearby match even when the same bank offers farther evidence", () => {
  const evidence = verifySemanticReliefRibPhotoEvidence(photo({ lines: 4 }), left);
  expect(evidence).not.toBeNull();
  if (!evidence) return;
  expect(Math.hypot(evidence.point[0] - left.hint[0], evidence.point[1] - left.hint[1]))
    .toBeLessThanOrEqual(.42 * (frame.lower[1] - frame.upper[1]));
});

test("does not infer a hidden bank or promote one line to a bank", () => {
  expect(verifySemanticReliefRibPhotoEvidence(photo({ hideLeft: true }), left)).toBeNull();
  expect(verifySemanticReliefRibPhotoEvidence(photo({ hideLeft: true }), right)).not.toBeNull();
  expect(verifySemanticReliefRibPhotoEvidence(photo({ lines: 1 }), left)).toBeNull();
});

test("requires two wider searches to agree when a verified frame stops above the bank", () => {
  const clipped: RibPhotoOptions = { ...right, frame: { upper: [.5, .34], lower: [.5, .46] }, hint: [.72, .53] };
  expect(verifySemanticReliefRibPhotoEvidence(photo(), clipped)).toBeNull();
  const extended = { ...clipped, allowExtendedWindow: true };
  const evidence = verifySemanticReliefRibPhotoEvidence(photo(), extended);
  expect(evidence?.lineCount).toBeGreaterThanOrEqual(7);
  expect(evidence?.point[0]).toBeGreaterThan(.67);
  expect(verifySemanticReliefRibPhotoEvidence(photo({ lines: 1 }), extended)).toBeNull();
  expect(verifySemanticReliefRibPhotoEvidence(photo(), { ...extended, hint: left.hint })).toBeNull();
});
