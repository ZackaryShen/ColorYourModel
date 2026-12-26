import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { applyQueuedPaintResult, queueHistoryAction, registerHistoryPaintApplier, registerHistoryScheduler, useUndoRedo } from "../../hooks/useHistory";
import { useMesh } from "../../hooks/useMesh";
import { useTauriCommand } from "../../hooks/useTauriCommand";
import { useAppStore } from "../../store/appStore";
import type { MeshData, PaintResult } from "../../types/mesh";
import { createSerialPaintQueue } from "../Viewport/paintQueue";
import { SegmentsPanel } from "./SegmentsPanel";

const { invoke } = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke }));

const gray = [105, 105, 105, 255];
const red: [number, number, number, number] = [240, 35, 20, 255];
const blue: [number, number, number, number] = [30, 80, 230, 255];
const faceColors = () => Array.from(useAppStore.getState().meshData!.faceColors);

function sample(tabId = 7): MeshData {
  return {
    tabId,
    vertices: [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
    faces: [0, 1, 2, 0, 1, 3, 1, 2, 3],
    faceColors: [...gray, ...gray, ...gray],
    segmentLabels: [2, 4, 8],
    bbox: { min: [0, 0, 0], max: [1, 1, 1] },
    faceCount: 3,
    segments: [
      { id: 2, name: "Blade", paintGroup: "Rotor", color: null, faceCount: 1 },
      { id: 4, name: "Hub", paintGroup: "Rotor", color: null, faceCount: 1 },
      { id: 8, name: "Base", color: null, faceCount: 1 },
    ],
  };
}

function withPaintFamily(keepAssembly = true): MeshData {
  const data = sample();
  data.segments[0].paintFamily = "Rotor";
  data.segments[2].paintFamily = "Rotor";
  if (!keepAssembly) for (const segment of data.segments) delete segment.paintGroup;
  return data;
}

function controlledResult() {
  let resolve!: (value: PaintResult) => void;
  const promise = new Promise<PaintResult>(finish => { resolve = finish; });
  return { promise, resolve };
}

function UndoButton() {
  const commands = useTauriCommand();
  const { undo } = useUndoRedo(commands);
  return <button onClick={() => void undo()}>Undo</button>;
}

const fill = () => screen.getByRole("button", { name: "Fill group with current color: Rotor" });
const group = () => screen.getByRole("button", { name: "Select group: Rotor" });

beforeEach(() => {
  invoke.mockReset();
  useAppStore.setState({
    language: "en", importBusy: false, saveBusy: false, isLoading: false,
    pendingImportPath: null, pendingCloseTabId: null, hiddenSegments: new Set(),
    segmentView: false, currentColor: red,
  });
  useAppStore.getState().setMeshData(sample());
  useAppStore.setState({ paintDirty: false });
});

describe("paint groups in the regions panel", () => {
  it("selects the parent without merging, expands leaves, and leaves them independently selectable", () => {
    render(<SegmentsPanel />);
    expect(screen.queryByText("Blade")).toBeNull();
    expect(screen.getByText("Base")).toBeTruthy();
    fireEvent.click(group());
    expect(group().getAttribute("aria-pressed")).toBe("true");
    expect(useAppStore.getState().viewSelectedRegions).toEqual([2, 4]);
    expect(useAppStore.getState().mergePicked).toEqual([]);
    expect(invoke).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Expand group: Rotor" }));
    expect(screen.getByText("Blade")).toBeTruthy();
    expect(screen.getByText("Hub")).toBeTruthy();
    fireEvent.click(screen.getByText("Blade"));
    expect(group().getAttribute("aria-pressed")).toBe("false");
    expect(useAppStore.getState().selectedSegment).toBe(2);
    expect(useAppStore.getState().viewSelectedRegions).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Collapse group: Rotor" }));
    expect(screen.queryByText("Blade")).toBeNull();
    expect(useAppStore.getState().meshData?.segmentLabels).toEqual([2, 4, 8]);
  });

  it("disables fill if a leaf is hidden or when the project is busy", () => {
    render(<SegmentsPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Expand group: Rotor" }));
    const bladeRow = within(screen.getByText("Blade").parentElement!);
    fireEvent.click(bladeRow.getByTitle("Toggle visibility · Alt+click = isolate"));
    expect((fill() as HTMLButtonElement).disabled).toBe(true);
    expect(useAppStore.getState().hiddenSegments).toEqual(new Set([2]));
    fireEvent.click(screen.getByRole("button", { name: "Hide group: Rotor" }));
    expect(useAppStore.getState().hiddenSegments).toEqual(new Set([2, 4]));
    fireEvent.click(screen.getByRole("button", { name: "Show group: Rotor" }));
    expect((fill() as HTMLButtonElement).disabled).toBe(false);
    act(() => useAppStore.setState({ saveBusy: true }));
    expect((fill() as HTMLButtonElement).disabled).toBe(true);
    expect(invoke).not.toHaveBeenCalled();
  });

  it("switches between overlapping layers without changing leaves, selection, or visibility on the new layer", () => {
    act(() => useAppStore.getState().setMeshData(withPaintFamily()));
    act(() => useAppStore.getState().setHiddenSegments(new Set([8])));
    render(<SegmentsPanel />);
    const byPart = screen.getByRole("button", { name: "By part" });
    expect(byPart.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(group());
    fireEvent.click(screen.getByRole("button", { name: "Expand group: Rotor" }));
    expect(useAppStore.getState().viewSelectedRegions).toEqual([2, 4]);
    expect(screen.getByText("Blade")).toBeTruthy();
    const byUse = screen.getByRole("button", { name: "By paint use" });
    fireEvent.click(byUse);
    expect(byUse.getAttribute("aria-pressed")).toBe("true");
    expect(useAppStore.getState().viewSelectedRegions).toEqual([]);
    expect(useAppStore.getState().hiddenSegments).toEqual(new Set([8]));
    expect(screen.queryByText("Blade")).toBeNull();
    expect(screen.getByText("Hub")).toBeTruthy();
    expect((fill() as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(group());
    expect(useAppStore.getState().viewSelectedRegions).toEqual([2, 8]);
    expect(useAppStore.getState().meshData?.segmentLabels).toEqual([2, 4, 8]);
    expect(invoke).not.toHaveBeenCalled();
  });

  it("opens a family-only file with its groups and no grouping controls", async () => {
    act(() => useAppStore.getState().setMeshData(withPaintFamily(false)));
    invoke.mockResolvedValueOnce({ updatedFaces: [], updatedColors: [] });
    render(<SegmentsPanel />);
    expect(screen.queryByRole("group", { name: "Region grouping" })).toBeNull();
    fireEvent.click(fill());
    await waitFor(() => expect(invoke).toHaveBeenCalledWith("fill_segments_paint", {
      labels: [2, 8], color: red, groupName: "Rotor", groupLayer: "family", tabId: 7,
    }));
  });

  it("clears the parent's outline when the underlying partition loses the group", () => {
    render(<SegmentsPanel />);
    fireEvent.click(group());
    const next = sample();
    for (const segment of next.segments) delete segment.paintGroup;
    act(() => useAppStore.getState().updateSegmentLabels([4, 2, 8], next.segments));
    expect(screen.queryByRole("button", { name: "Select group: Rotor" })).toBeNull();
    expect(useAppStore.getState().viewSelectedRegions).toEqual([]);
    expect(useAppStore.getState().viewSelectedPaintGroup).toBeNull();
    expect(screen.getByText("Blade")).toBeTruthy();
  });

  it("scrolls a newly expanded group inside its list and retains the ordinary 180px cap", () => {
    render(<SegmentsPanel />);
    const list = screen.getByRole("region", { name: "Region groups" });
    const row = group().closest<HTMLElement>("[data-paint-group]")!;
    expect(within(group()).getByTitle("Rotor")).toBeTruthy();
    expect(screen.queryByText("Scroll for more regions")).toBeNull();
    list.scrollTop = 50;
    Object.defineProperty(list, "clientHeight", { value: 220 });
    Object.defineProperty(list, "scrollHeight", { value: 600 });
    vi.spyOn(list, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 100, 260, 220));
    vi.spyOn(row, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 240, 260, 300));
    fireEvent.click(screen.getByRole("button", { name: "Expand group: Rotor" }));
    expect(list.scrollTop).toBe(190);
    expect(screen.getByText("Scroll for more regions")).toBeTruthy();

    const next = sample();
    for (const segment of next.segments) delete segment.paintGroup;
    act(() => useAppStore.getState().setSegmentMetadata(next.segments));
    expect(screen.queryByRole("region", { name: "Region groups" })).toBeNull();
    expect(list.style.maxHeight).toBe("180px");
  });

  it("applies consecutive fills and then undo in order without a mounted viewport", async () => {
    const first = controlledResult();
    invoke.mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce({ updatedFaces: [1], updatedColors: [blue] })
      .mockResolvedValueOnce({ applied: true, full: false, faces: [1], colors: gray, canUndo: true, canRedo: true });
    act(() => useAppStore.getState().setSegmentView(true));
    render(<><SegmentsPanel /><UndoButton /></>);
    fireEvent.click(group());
    fireEvent.click(fill());
    await waitFor(() => expect(invoke).toHaveBeenCalledTimes(1));
    expect(invoke).toHaveBeenNthCalledWith(1, "fill_segments_paint", {
      labels: [2, 4], color: red, groupName: "Rotor", groupLayer: "assembly", tabId: 7,
    });
    act(() => useAppStore.getState().setCurrentColor(blue));
    fireEvent.click(fill());
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(invoke).toHaveBeenCalledTimes(1);
    await act(async () => {
      first.resolve({ updatedFaces: [0], updatedColors: [red] });
      await queueHistoryAction(async () => {});
    });
    expect(invoke).toHaveBeenNthCalledWith(2, "fill_segments_paint", {
      labels: [2, 4], color: blue, groupName: "Rotor", groupLayer: "assembly", tabId: 7,
    });
    expect(invoke).toHaveBeenNthCalledWith(3, "undo", { tabId: 7 });
    expect(faceColors()).toEqual([...red, ...gray, ...gray]);
    expect(useAppStore.getState().canRedo).toBe(true);
    expect(useAppStore.getState().segmentView).toBe(false);
    expect(useAppStore.getState().viewSelectedPaintGroup).toBeNull();
    expect(useAppStore.getState().viewSelectedRegions).toEqual([]);
    expect(useAppStore.getState().paintDirty).toBe(true);
  });

  it("discards a response and queued operations when the tab generation changes", async () => {
    const first = controlledResult();
    invoke.mockReturnValueOnce(first.promise);
    render(<SegmentsPanel />);
    fireEvent.click(fill());
    await waitFor(() => expect(invoke).toHaveBeenCalledTimes(1));
    fireEvent.click(fill());
    act(() => useAppStore.getState().setMeshData(sample(8)));
    await act(async () => {
      first.resolve({ updatedFaces: [0], updatedColors: [red] });
      await queueHistoryAction(async () => {});
    });
    expect(invoke).toHaveBeenCalledTimes(1);
    expect(faceColors()).toEqual([...gray, ...gray, ...gray]);
    expect(useAppStore.getState().canUndo).toBe(false);
  });

  it("cancels a queued fill on layer switch and applies any completed old-layer patch to its original faces", async () => {
    act(() => useAppStore.getState().setMeshData(withPaintFamily()));
    const pending = controlledResult();
    invoke.mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce({ updatedFaces: [0, 2], updatedColors: [blue, blue] });
    render(<SegmentsPanel />);
    fireEvent.click(fill());
    await waitFor(() => expect(invoke).toHaveBeenCalledTimes(1));
    fireEvent.click(fill());
    fireEvent.click(screen.getByRole("button", { name: "By paint use" }));
    fireEvent.click(group());
    await act(async () => {
      pending.resolve({ updatedFaces: [0, 1], updatedColors: [red, red] });
      await queueHistoryAction(async () => {});
    });
    expect(invoke).toHaveBeenCalledTimes(1);
    expect(useAppStore.getState().viewSelectedRegions).toEqual([2, 8]);
    expect(faceColors()).toEqual([...red, ...red, ...gray]);

    act(() => useAppStore.getState().setCurrentColor(blue));
    fireEvent.click(fill());
    await act(async () => { await queueHistoryAction(async () => {}); });
    expect(invoke).toHaveBeenNthCalledWith(2, "fill_segments_paint", {
      labels: [2, 8], color: blue, groupName: "Rotor", groupLayer: "family", tabId: 7,
    });
    expect(faceColors()).toEqual([...blue, ...red, ...blue]);
  });

  it("re-checks visibility when a queued fill reaches the backend", async () => {
    const first = controlledResult();
    invoke.mockReturnValueOnce(first.promise);
    render(<SegmentsPanel />);
    fireEvent.click(fill());
    await waitFor(() => expect(invoke).toHaveBeenCalledTimes(1));
    fireEvent.click(fill());
    fireEvent.click(screen.getByRole("button", { name: "Hide group: Rotor" }));
    await act(async () => {
      first.resolve({ updatedFaces: [0], updatedColors: [red] });
      await queueHistoryAction(async () => {});
    });
    expect(invoke).toHaveBeenCalledTimes(1);
    expect(useAppStore.getState().statusMessage).toBe("segments.paintGroupShowMembers");
  });

  it("updates the paint buffer without corrupting the visible segment palette", () => {
    act(() => useAppStore.getState().setSegmentView(true));
    const { result } = renderHook(useMesh);
    const geometry = result.current.buildGeometry()!;
    result.current.publishGeometry(geometry);
    const displayed = [...geometry.getAttribute("color").array];
    const detach = registerHistoryPaintApplier((faces, colors) => {
      result.current.updateFaceColors(faces, colors, true);
    });
    try {
      act(() => applyQueuedPaintResult({ updatedFaces: [0], updatedColors: [red] }));
      expect([...geometry.getAttribute("color").array]).toEqual(displayed);
      expect(faceColors()).toEqual([...red, ...gray, ...gray]);
      act(() => useAppStore.getState().setSegmentView(false));
      const color = result.current.buildGeometry()!.getAttribute("color");
      expect(color.getX(0)).toBeCloseTo(red[0] / 255);
      expect(color.getY(0)).toBeCloseTo(red[1] / 255);
      expect(color.getZ(0)).toBeCloseTo(red[2] / 255);
    } finally {
      detach();
    }
  });

  it("keeps a pending paint patch ahead of later actions when the viewport unmounts", async () => {
    const results: string[] = [];
    const queue = createSerialPaintQueue<() => Promise<void>>(action => action());
    const detach = registerHistoryScheduler(action => queue.enqueueAction(action));
    let finish!: () => void;
    let started!: () => void;
    const waiting = new Promise<void>(resolve => { started = resolve; });
    const inFlight = queueHistoryAction(async () => {
      await new Promise<void>(resolve => { finish = resolve; started(); });
      results.push("paint");
    });
    await waiting;
    const cancelled = queueHistoryAction(async () => { results.push("cancelled"); });
    detach();
    queue.cancel();
    const fallback = queueHistoryAction(async () => { results.push("fallback"); });
    await cancelled;
    expect(results).toEqual([]);
    finish();
    await Promise.all([inFlight, fallback]);
    expect(results).toEqual(["paint", "fallback"]);
  });
});
