import { expect, it } from "vitest";
import { decodeHistory } from "./historyResponse";

function response(full: boolean) {
  const tail = new TextEncoder().encode(
    JSON.stringify({
      full,
      applied: true,
      hasGradientPaint: false,
      hasProjectionPaint: true,
      faces: [],
      colors: [],
      segments: full ? [{ id: 2 }] : null,
      segmentLabels: null,
      faceColors: null,
      canUndo: false,
      canRedo: true,
      gradientContext: null,
    })
  );
  const bytes = new ArrayBuffer(24 + tail.length);
  new Uint32Array(bytes, 0, 4).set([0x31485943, 2, 2, 1]);
  new Uint8Array(bytes, 16, 8).set([10, 20, 30, 255, 9, 8, 7, 21]);
  new Uint8Array(bytes, 24).set(tail);
  return bytes;
}

it("reads incremental history straight from the wire, retaining alpha and undo metadata", () => {
  const bytes = response(false);
  const step = decodeHistory(bytes, 5);
  expect(step.canRedo).toBe(true);
  expect(step.gradientContext).toBeNull();
  expect(Array.from(step.faces)).toEqual([2, 1]);
  expect(step.colors).toBeInstanceOf(Uint8Array);
  expect((step.colors as Uint8Array).buffer).toBe(bytes);
  expect(step.colors[7]).toBe(21);
});

it("accepts full labels only for this model and rejects out-of-range deltas before writes", () => {
  const step = decodeHistory(response(true), 2);
  expect(Array.from(step.segmentLabels!)).toEqual([2, 1]);
  expect(step.faceColors?.[0]).toBe(10);
  expect(() => decodeHistory(response(true), 4)).toThrow();
  expect(() => decodeHistory(response(false), 2)).toThrow();
  expect(() => decodeHistory(response(false).slice(0, 20), 5)).toThrow();
});
