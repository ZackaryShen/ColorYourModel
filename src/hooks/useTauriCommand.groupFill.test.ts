import { act, renderHook, waitFor } from "@testing-library/react";
import { invoke } from "@tauri-apps/api/core";
import { beforeEach, expect, it, vi } from "vitest";
import { useAppStore } from "../store/appStore";
import type { MeshData } from "../types/mesh";
import { COMPACT_GROUP_FILL_MIN_FACES, decodeGroupFillResponse } from "../utils/groupFillResponse";
import { registerHistoryPaintApplier } from "./useHistory";
import { useTauriCommand } from "./useTauriCommand";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
const color: [number, number, number, number] = [17, 42, 233, 91];

function bitmap(faceCount: number, changedFaces: number[]) {
  const bytes = new Uint8Array(20 + Math.ceil(faceCount / 8));
  bytes.set([67, 89, 77, 70, 1, 1, 0, 0]);
  const header = new DataView(bytes.buffer);
  header.setUint32(8, faceCount, true);
  header.setUint32(12, changedFaces.length, true);
  bytes.set(color, 16);
  for (const face of changedFaces) bytes[20 + Math.floor(face / 8)] |= 1 << (face % 8);
  return bytes;
}

function model(faceCount: number, tabId = 7): MeshData {
  return {
    tabId, vertices: [], faces: [], faceCount, faceColors: new Uint8Array(4 * faceCount),
    segmentLabels: [], bbox: { min: [0, 0, 0], max: [1, 1, 1] },
    segments: [
      { id: 1, name: "One", paintGroup: "Pair", color: null, faceCount: 1 },
      { id: 2, name: "Two", paintGroup: "Pair", color: null, faceCount: 1 },
    ],
  };
}

beforeEach(() => {
  vi.mocked(invoke).mockReset();
  useAppStore.setState({
    language: "en", paintDirty: false, importBusy: false, saveBusy: false,
    isLoading: false, pendingImportPath: null, pendingCloseTabId: null,
    hiddenSegments: new Set(), segmentView: false,
  });
});

it("decodes native face IDs from buffers, offset views and Tauri fallback arrays", () => {
  const bytes = bitmap(19, [0, 7, 8, 18]);
  const offset = new Uint8Array(bytes.length + 4);
  offset.set(bytes, 4);
  for (const wire of [bytes.buffer, offset.subarray(4), Array.from(bytes)]) {
    const patch = decodeGroupFillResponse(wire, 19, color);
    expect(patch.updatedFaces).toEqual([0, 7, 8, 18]);
    expect(patch.updatedColors).toEqual([color, color, color, color]);
    expect(patch.updatedColors[0]).toBe(patch.updatedColors[3]);
    expect(patch.hasProjectionPaint).toBe(true);
  }
  const noOp = bitmap(19, []);
  noOp[5] = 0;
  expect(decodeGroupFillResponse(noOp.buffer, 19, color))
    .toEqual({ updatedFaces: [], updatedColors: [], hasProjectionPaint: false });
});

it("rejects unsupported versions and flags, wrong mesh or color, and malformed bitmaps", () => {
  const correct = bitmap(19, [0, 7, 8, 18]);
  for (const [index, value] of [
    [0, 0], [4, 2], [5, 2], [7, 1], [8, 20], [12, 20], [12, 5],
    [12, 3], [18, 1], [22, 0b0000_1100],
  ]) {
    const wrong = correct.slice();
    wrong[index] = value;
    expect(() => decodeGroupFillResponse(wrong.buffer, 19, color)).toThrow();
  }
  expect(() => decodeGroupFillResponse(correct.subarray(0, 10), 19, color)).toThrow();
  expect(() => decodeGroupFillResponse(correct.subarray(0, -1), 19, color)).toThrow();
  const trailing = new Uint8Array(correct.length + 1);
  trailing.set(correct);
  expect(() => decodeGroupFillResponse(trailing, 19, color)).toThrow();
  const invalidByte = Array.from(correct);
  invalidByte[20] += 256;
  expect(() => decodeGroupFillResponse(invalidByte, 19, color)).toThrow();
});

it("requests JSON below threshold and applies one compact patch at the threshold", async () => {
  const count = COMPACT_GROUP_FILL_MIN_FACES;
  useAppStore.getState().setMeshData(model(count - 1));
  const legacy = renderHook(useTauriCommand);
  vi.mocked(invoke).mockResolvedValueOnce({ updatedFaces: [], updatedColors: [] });
  await act(() => legacy.result.current.fillSegments("assembly", "Pair", [1, 2], color));
  expect(invoke).toHaveBeenLastCalledWith("fill_segments_paint", {
    tabId: 7, groupLayer: "assembly", groupName: "Pair", labels: [1, 2], color,
  });
  legacy.unmount();

  useAppStore.getState().setMeshData(model(count));
  const historyVersion = useAppStore.getState().historyVersion;
  const { result } = renderHook(useTauriCommand);
  const applier = vi.fn((faces, colors) => useAppStore.getState().applyFaceColors(faces, colors));
  const detach = registerHistoryPaintApplier(applier);
  try {
    vi.mocked(invoke).mockResolvedValueOnce(bitmap(count, [0, 8, count - 1]).buffer);
    await act(() => result.current.fillSegments("assembly", "Pair", [1, 2], color));
    expect(invoke).toHaveBeenLastCalledWith("fill_segments_paint", {
      tabId: 7, groupLayer: "assembly", groupName: "Pair", labels: [1, 2], color, compact: true,
    });
    expect(applier).toHaveBeenCalledTimes(1);
    expect(applier).toHaveBeenCalledWith([0, 8, count - 1], [color, color, color]);
    const state = useAppStore.getState();
    expect(Array.from(state.meshData!.faceColors.slice(-4))).toEqual(color);
    expect(state.meshData!.hasProjectionPaint).toBe(true);
    expect(state.historyVersion).toBe(historyVersion + 1);
    expect(state.canUndo).toBe(true);
    vi.mocked(invoke).mockResolvedValueOnce(bitmap(count, []).buffer);
    await act(() => result.current.fillSegments("assembly", "Pair", [1, 2], color));
    expect(applier).toHaveBeenCalledTimes(1);
    expect(useAppStore.getState().historyVersion).toBe(historyVersion + 1);
  } finally {
    detach();
  }
});

it("discards a compact response from the old epoch of the same tab", async () => {
  const count = COMPACT_GROUP_FILL_MIN_FACES;
  useAppStore.getState().setMeshData(model(count));
  const { result } = renderHook(useTauriCommand);
  let resolve!: (value: ArrayBufferLike) => void;
  vi.mocked(invoke).mockImplementationOnce(() => new Promise(finish => { resolve = finish; }));
  const fill = result.current.fillSegments("assembly", "Pair", [1, 2], color);
  await waitFor(() => expect(invoke).toHaveBeenCalledTimes(1));
  act(() => useAppStore.getState().setMeshData(model(count)));
  const before = useAppStore.getState();
  await act(async () => {
    resolve(bitmap(count, [0, count - 1]).buffer);
    await fill;
  });
  expect(useAppStore.getState().meshData).toBe(before.meshData);
  expect(useAppStore.getState().historyVersion).toBe(before.historyVersion);
  expect(useAppStore.getState().statusMessage).toBe(before.statusMessage);
});
