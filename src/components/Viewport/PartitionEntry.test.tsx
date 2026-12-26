import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { useAppStore } from "../../store/appStore";
import { PartitionEntry } from "./PartitionEntry";
import type { MeshData } from "../../types/mesh";

const { invoke } = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke }));
const blank: MeshData = { tabId: 12, tabs: [{ id: 12, name: "white", faceCount: 1, dirty: true }], vertices: [0,0,0, 1,0,0, 0,1,0], faces: [0,1,2],
  faceColors: new Uint8Array([138,138,138,255]), faceCount: 1, segmentLabels: [0], segments: [],
  bbox: { min: [0,0,0], max: [1,1,0] } };
const partition = { segments: [{ id: 0, name: "Region 1", color: null, faceCount: 1 }], segmentLabels: [0] };

beforeEach(() => {
  invoke.mockReset();
  useAppStore.setState({ isLoading: false, importBusy: false, saveBusy: false, pendingImportPath: null,
    pendingCloseTabId: null, language: "zh", activeTool: "view", segmentView: false, segmentViewHint: false });
  useAppStore.getState().setMeshData(blank);
});

it("starts a real tab-owned fusion without opening Seeds and offers the resulting region view", async () => {
  invoke.mockResolvedValue(partition);
  expect(useAppStore.getState().paintDirty).toBe(true);
  render(<PartitionEntry />);
  await userEvent.click(screen.getByRole("button", { name: "一键分区" }));
  expect(invoke).toHaveBeenCalledWith("fuse_segmentation", { tabId: 12, cutThreshold: 2, minRegionFaces: 0, dihedralDeg: 5, eyeFaceIndices: [] });
  await waitFor(() => expect(useAppStore.getState().segments).toHaveLength(1));
  expect(useAppStore.getState().activeTool).toBe("fill");
  expect(useAppStore.getState().segmentViewHint).toBe(true);
  expect(useAppStore.getState().canUndo).toBe(true);
  expect(screen.queryByText("一键分区")).toBeNull();
});

it.each([{ engineeringState: "restored" }, { texturePainting: true }, { faceColors: [15,20,25,255] }])(
  "does not interrupt a restored or coloured mesh", (overrides) => {
    useAppStore.getState().setMeshData({ ...blank, ...overrides } as MeshData);
    render(<PartitionEntry />);
    expect(screen.queryByText("一键分区")).toBeNull();
  });

it("does not clear another plate's progress or suggest stale results", async () => {
  let finish!: (value: typeof partition) => void;
  invoke.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  render(<PartitionEntry />);
  await userEvent.click(screen.getByRole("button", { name: "一键分区" }));
  expect(useAppStore.getState().loadingKind).toBe("segment");
  act(() => useAppStore.getState().setMeshData({ ...blank, tabId: 13 }));
  await act(async () => { finish(partition); });
  expect(useAppStore.getState().segments).toHaveLength(0);
  expect(useAppStore.getState().segmentViewHint).toBe(false);
  expect(useAppStore.getState().isLoading).toBe(true);
});


it("retains the tool chosen while partitioning", async () => {
  let finish!: (value: typeof partition) => void;
  invoke.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  render(<PartitionEntry />);
  await userEvent.click(screen.getByRole("button", { name: "一键分区" }));
  act(() => useAppStore.getState().setActiveTool("brush"));
  await act(async () => { finish(partition); });
  expect(useAppStore.getState().activeTool).toBe("brush");
});

it("keeps the original tool and offers retry when fusion fails", async () => {
  invoke.mockRejectedValue(new Error("Failed to partition"));
  render(<PartitionEntry />);
  await userEvent.click(screen.getByRole("button", { name: "一键分区" }));
  expect(useAppStore.getState().activeTool).toBe("view");
  expect(screen.getByRole("button", { name: "一键分区" })).toBeTruthy();
});

it("shows the surface colour when opening a blank plate from another plate's region display", () => {
  useAppStore.getState().setSegmentView(true);
  useAppStore.getState().setMeshData({ ...blank, tabId: 22 });
  expect(useAppStore.getState().segmentView).toBe(false);
});
