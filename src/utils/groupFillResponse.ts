import type { PaintResult } from "../types/mesh";

// Preserve the original JSON path for smaller meshes.
export const COMPACT_GROUP_FILL_MIN_FACES = 500_000;

export type GroupFillResponse = PaintResult | ArrayBuffer | Uint8Array | number[];
const HEADER_SIZE = 20;
const MAGIC = 0x43594d46; // CYMF

/** Decode the binary group-fill patch. The JSON fallback is already decoded. */
export function decodeGroupFillResponse(
  response: GroupFillResponse,
  expectedFaceCount: number,
  expectedColor: readonly [number, number, number, number],
): PaintResult {
  let bytes: Uint8Array;
  if (response instanceof ArrayBuffer) {
    bytes = new Uint8Array(response);
  } else if (response instanceof Uint8Array) {
    bytes = response;
  } else if (Array.isArray(response)) {
    // The Tauri postMessage fallback can send raw bytes as a JS array.
    const expectedLength = HEADER_SIZE + Math.ceil(expectedFaceCount / 8);
    if (response.length !== expectedLength) throw new Error("Invalid group fill response size");
    bytes = new Uint8Array(response.length);
    for (let i = 0; i < response.length; i++) {
      const byte = response[i];
      if (!Number.isInteger(byte) || byte < 0 || byte > 255) {
        throw new Error("Invalid byte in group fill response");
      }
      bytes[i] = byte;
    }
  } else {
    return response;
  }

  if (bytes.length < HEADER_SIZE) throw new Error("Incomplete group fill response");
  const header = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const flags = bytes[5];
  if (header.getUint32(0) !== MAGIC || bytes[4] !== 1 || (flags & ~1) !== 0 ||
      header.getUint16(6) !== 0) {
    throw new Error("Unsupported group fill response header");
  }
  const faceCount = header.getUint32(8, true);
  const changedCount = header.getUint32(12, true);
  if (faceCount !== expectedFaceCount || changedCount > faceCount ||
      bytes.length !== HEADER_SIZE + Math.ceil(faceCount / 8)) {
    throw new Error("Invalid group fill response size");
  }
  const remaining = faceCount % 8;
  if (remaining !== 0 && (bytes[bytes.length - 1] >>> remaining) !== 0) {
    throw new Error("Invalid padding in group fill response");
  }
  const color = Array.from(bytes.subarray(16, 20));
  if (color.some((value, channel) => value !== expectedColor[channel])) {
    throw new Error("Group fill response color does not match the requested color");
  }

  const updatedFaces = new Array<number>(changedCount);
  let index = 0;
  for (let i = HEADER_SIZE; i < bytes.length; i++) {
    let bits = bytes[i];
    while (bits !== 0) {
      if (index === changedCount) throw new Error("Invalid group fill change count");
      const bit = 31 - Math.clz32(bits & -bits);
      updatedFaces[index++] = (i - HEADER_SIZE) * 8 + bit;
      bits &= bits - 1;
    }
  }
  if (index !== changedCount) throw new Error("Invalid group fill change count");
  return {
    updatedFaces,
    updatedColors: new Array<number[]>(changedCount).fill(color),
    hasProjectionPaint: (flags & 1) !== 0,
  };
}
