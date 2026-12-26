import type { HistoryResult } from "../types/mesh";

// CYH1: count, u32 face IDs (or full labels), RGBA bytes, then JSON metadata.
// Keep the optional gradientContext distinction between omitted and null.
export function decodeHistory(bytes: ArrayBuffer, faceCount: number): HistoryResult {
  if (bytes.byteLength < 8) throw new Error("Incomplete history header");
  const header = new DataView(bytes);
  const count = header.getUint32(4, true);
  const offset = 8 + count * 8;
  if (header.getUint32(0, true) !== 0x31485943 || offset >= bytes.byteLength) {
    throw new Error("Invalid history buffer");
  }
  const step: HistoryResult = JSON.parse(new TextDecoder().decode(new Uint8Array(bytes, offset)));
  const ids = new Uint32Array(bytes, 8, count);
  const colors = new Uint8Array(bytes, 8 + count * 4, count * 4);
  if (step.full) {
    if (count !== faceCount || !step.segments) throw new Error("History model mismatch");
    step.segmentLabels = ids;
    step.faceColors = colors;
  } else {
    for (let i = 0; i < count; ++i) if (ids[i] >= faceCount) throw new Error("Invalid history face");
    step.faces = ids;
    step.colors = colors;
  }
  return step;
}
