import { describe, it, expect, vi, beforeEach } from "vitest";
import { Profiler } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SegmentsPanel } from "./SegmentsPanel/SegmentsPanel";
import { useAppStore } from "../store/appStore";

// ── Tauri `invoke` mock with call capture (same approach as SeedPanel.test) ──
const { mockInvoke, calls } = vi.hoisted(() => {
  const calls: { cmd: string; args: unknown }[] = [];
  const mockInvoke = vi.fn(async (cmd: string, args: unknown) => {
    calls.push({ cmd, args });
    if (cmd === "merge_segments") {
      // r2 (id 2) absorbed into r1 (id 1): one region left in the mocked result.
      return {
        segments: [{ id: 1, name: "r1", color: null, faceCount: 30 }],
        segmentLabels: [1, 1, 1],
        movedFaces: 20,
      };
    }
    return {};
  });
  return { mockInvoke, calls };
});

vi.mock("@tauri-apps/api/core", () => ({ invoke: mockInvoke }));

const resetStore = () => {
  useAppStore.setState({
    segments: [
      { id: 1, name: "r1", color: null, faceCount: 10 },
      { id: 2, name: "r2", color: null, faceCount: 20 },
      { id: 3, name: "r3", color: null, faceCount: 30 },
    ],
    selectedSegment: null,
    hiddenSegments: new Set(),
    viewSelectedRegions: [],
    undoLassoPoint: null,
    mergePicked: [],
    isLoaded: true,
    statusMessage: "",
    // Pin UI language: these tests assert Chinese strings regardless of the
    // environment locale (same precedent as SeedPanel.test).
    language: "zh",
  } as Partial<ReturnType<typeof useAppStore.getState>>);
};

beforeEach(() => {
  calls.length = 0;
  resetStore();
});

it("sorts and filters without changing the selection or merge anchor", async () => {
  const user = userEvent.setup();
  const {container} = render(<SegmentsPanel />);
  await user.click(screen.getByText("r1"));
  await user.click(screen.getByRole("button", {name: "查找分区"}));
  await user.selectOptions(screen.getByRole("combobox"), "faces");
  expect(container.querySelector(".region-name")?.textContent).toBe("r3");
  await user.type(screen.getByRole("searchbox"), "r2");
  expect(container.querySelectorAll(".region-row")).toHaveLength(1);
  expect(useAppStore.getState().mergePicked).toEqual([1]);
  await user.keyboard("{Escape}");
  expect(container.querySelectorAll(".region-row")).toHaveLength(3);
});

// user-event v14 does not forward per-call modifier options on click(); the
// reliable way to simulate Ctrl+click is holding Control via the keyboard
// state around the click (verified by probe).
const ctrlClick = async (
  user: ReturnType<typeof userEvent.setup>,
  el: HTMLElement
) => {
  await user.keyboard("{Control>}");
  await user.click(el);
  await user.keyboard("{/Control}");
};

// Issue #16: panel rows must drive the SAME store-backed merge multi-select as
// the viewport's Ctrl+click, and merging goes through the shared hook with
// (anchor, rest) argument order.
describe("SegmentsPanel merge multi-select (store-backed picked)", () => {
  it("ctrl+click two rows → merge button names the anchor → merge_segments(anchor, [rest]) → picked collapses to [anchor]", async () => {
    const user = userEvent.setup();
    render(<SegmentsPanel />);

    // No merge button while fewer than two rows are picked.
    expect(screen.queryByRole("button", { name: /合并/ })).toBeNull();

    await ctrlClick(user, screen.getByText("r1"));
    await ctrlClick(user, screen.getByText("r2"));

    // Ordered store selection with first-pick-is-anchor; highlight follows it.
    expect(useAppStore.getState().mergePicked).toEqual([1, 2]);
    expect(useAppStore.getState().selectedSegment).toBe(1);

    // Button text names the anchor, not just the count.
    const mergeBtn = screen.getByRole("button", { name: "合并 2 个分区到「r1」" });
    await user.click(mergeBtn);

    await waitFor(() =>
      expect(calls.some((c) => c.cmd === "merge_segments")).toBe(true)
    );
    const merge = calls.find((c) => c.cmd === "merge_segments")!;
    expect(merge.args).toEqual({ targetId: 1, sourceIds: [2] });

    // After success the selection collapses to the anchor so the user can keep
    // merging into it, and the status bar reports the moved face count.
    await waitFor(() =>
      expect(useAppStore.getState().mergePicked).toEqual([1])
    );
    expect(useAppStore.getState().selectedSegment).toBe(1);
    expect(useAppStore.getState().statusMessage).toContain("已合并 2 个分区（20 个面）");
  });

  it("plain click re-anchors the selection to one row; clicking it again deselects", async () => {
    const user = userEvent.setup();
    render(<SegmentsPanel />);

    await ctrlClick(user, screen.getByText("r1"));
    await ctrlClick(user, screen.getByText("r2"));
    expect(useAppStore.getState().mergePicked).toEqual([1, 2]);

    // Plain click discards the multi-select and re-anchors to r3.
    await user.click(screen.getByRole("button", { name: /r3/ , pressed: false }));
    expect(useAppStore.getState().mergePicked).toEqual([3]);
    expect(useAppStore.getState().selectedSegment).toBe(3);

    // Clicking the only picked row again clears the merge selection.
    await user.click(screen.getByRole("button", { name: /#4 r3/, pressed: true }));
    expect(useAppStore.getState().mergePicked).toEqual([]);
  });
});

describe("selected region inspector", () => {
  it("retires a viewport selection when a list row becomes the shortcut target", async () => {
    const user = userEvent.setup();
    useAppStore.setState({ viewSelectedRegions: [1] });
    render(<SegmentsPanel />);
    await user.click(screen.getByText("r2"));
    expect(useAppStore.getState()).toMatchObject({ viewSelectedRegions: [], selectedSegment: 2, mergePicked: [2] });
    act(() => useAppStore.getState().setHiddenSegments(new Set([2])));
    expect(screen.queryByRole("button", { name: "再切" })).toBeNull();
    act(() => useAppStore.getState().setHiddenSegments(new Set()));
    expect(screen.getByRole("button", { name: "再切" })).toBeTruthy();
  });

  it("restores the single editing target on show, unless another row was chosen", async () => {
    const user = userEvent.setup();
    render(<SegmentsPanel />);
    const eye = screen.getByRole("button", { name: /显隐.*r1/ });
    await user.click(screen.getByText("r1"));
    await user.click(eye);
    expect(screen.queryByRole("button", { name: "再切" })).toBeNull();
    await user.click(eye);
    expect(useAppStore.getState().selectedSegment).toBe(1);
    await user.click(screen.getByRole("button", { name: "再切" }));
    expect(screen.getByRole("combobox")).toBeTruthy();
    await user.click(eye);
    await user.click(screen.getByText("r2"));
    await user.click(eye);
    expect(useAppStore.getState().selectedSegment).toBe(2);
    await ctrlClick(user, screen.getByText("r1"));
    await user.click(eye);
    await user.click(eye);
    expect(screen.getByRole("button", { name: "合并 2 个分区到「r2」" })).toBeTruthy();
  });

  it("shows one set of scoped actions after selecting a numbered region", async () => {
    const user = userEvent.setup();
    render(<SegmentsPanel />);
    expect(screen.queryByRole("slider")).toBeNull();
    await user.click(screen.getByText("r2"));
    expect(screen.getByRole("slider", { name: /棱角/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "重命名" })).toBeTruthy();
    expect(screen.getByText("#3")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "再切" }));
    expect(screen.getAllByRole("option")).toHaveLength(8);
    await user.click(screen.getByRole("button", { name: "仅显示此区" }));
    expect([...useAppStore.getState().hiddenSegments]).toEqual([1, 3]);
    expect(screen.getByText("已隐藏 2 个")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "全部显示" }));
    expect(useAppStore.getState().hiddenSegments.size).toBe(0);
    await ctrlClick(user, screen.getByText("r1"));
    expect(screen.queryByRole("slider")).toBeNull();
    expect(screen.getByRole("button", { name: "合并 2 个分区到「r2」" })).toBeTruthy();
  });

  it("hovering a visible row highlights it without selecting or changing the active tool", async () => {
    const user = userEvent.setup();
    useAppStore.setState({ activeTool: "brush", hiddenSegments: new Set([3]) });
    render(<SegmentsPanel />);
    await user.hover(screen.getByText("r1"));
    expect(useAppStore.getState().inspectorHover).toBe(1);
    expect(useAppStore.getState().selectedSegment).toBeNull();
    expect(useAppStore.getState().activeTool).toBe("brush");
    await user.hover(screen.getByText("r3"));
    expect(useAppStore.getState().inspectorHover).toBeNull();
  });
});


it("tracks model hover without re-rendering the entire region list", async () => {
  const onRender = vi.fn();
  useAppStore.setState({ hoveredSegment: null, segmentView: true });
  const {container} = render(<Profiler id="regions" onRender={onRender}><SegmentsPanel /></Profiler>);
  onRender.mockClear();
  act(() => useAppStore.setState({ hoveredSegment: 1 }));
  expect(screen.getByText("r1").closest(".region-row")?.getAttribute("data-hovered")).toBe("true");
  act(() => useAppStore.setState({ hoveredSegment: 3 }));
  expect(container.querySelectorAll('[data-hovered="true"]')).toHaveLength(1);
  expect(screen.getByText("r3").closest(".region-row")?.getAttribute("data-hovered")).toBe("true");
  expect(onRender).not.toHaveBeenCalled();
  act(() => useAppStore.setState({ hiddenSegments: new Set([3]) }));
  expect(container.querySelector('[data-hovered="true"]')).toBeNull();
});

it("displays the localised ordinal for a default manual label without duplicating its raw ID", () => {
  useAppStore.setState({ segments: [{ id: 100020, name: "Region 21", color: null, faceCount: 63 }] });
  render(<SegmentsPanel />);
  expect(screen.getByText("分区 21")).toBeTruthy();
  expect(screen.queryByText("#100020")).toBeNull();
});

it("reserves the first Escape for an unfinished lasso, and clears both selection sets on the next Escape", async () => {
  const user = userEvent.setup();
  useAppStore.setState({ activeTool: "lasso", selectedSegment: 2, mergePicked: [2,1], viewSelectedRegions: [3], undoLassoPoint: vi.fn() });
  render(<SegmentsPanel />);
  await user.keyboard("{Escape}");
  expect(useAppStore.getState().mergePicked).toEqual([2,1]);
  expect(useAppStore.getState().selectedSegment).toBe(2);
  expect(useAppStore.getState().viewSelectedRegions).toEqual([3]);
  act(() => useAppStore.setState({ undoLassoPoint: null }));
  await user.keyboard("{Escape}");
  expect(useAppStore.getState().mergePicked).toEqual([]);
  expect(useAppStore.getState().viewSelectedRegions).toEqual([]);
  expect(useAppStore.getState().selectedSegment).toBeNull();
});


it("sends the chosen crease threshold to the selected label and retains the promoted piece", async () => {
  const user = userEvent.setup();
  render(<SegmentsPanel />);
  await user.click(screen.getByText("r2"));
  fireEvent.change(screen.getByRole("slider", { name: /棱角/ }), { target: { value: "52" } });
  const kept = { id: 100001, name: "Region 2", color: null, faceCount: 16 };
  mockInvoke.mockResolvedValueOnce({ segments: [kept], segmentLabels: [100001], keptLabel: 100001, movedFaces: 4 });
  await user.click(screen.getByRole("button", { name: "按棱角拆分" }));
  expect(mockInvoke).toHaveBeenCalledWith("split_segment", { label: 2, method: { type: "crease", thresholdDeg: 52 } });
  expect(useAppStore.getState().selectedSegment).toBe(100001);
  expect(useAppStore.getState().mergePicked).toEqual([100001]);
});

it("maps the region-scale slider into the FH payload for just the selected label", async () => {
  const user = userEvent.setup();
  render(<SegmentsPanel />);
  await user.click(screen.getByText("r3"));
  await user.click(screen.getByRole("button", { name: "再切" }));
  await user.selectOptions(screen.getByRole("combobox"), "fhGraph");
  fireEvent.change(screen.getByRole("slider", { name: /分区尺度/ }), { target: { value: "18" } });
  mockInvoke.mockResolvedValueOnce({ segments: [], segmentLabels: [] });
  await user.click(screen.getByRole("button", { name: "重新切分" }));
  expect(mockInvoke).toHaveBeenCalledWith("resegment_region", { label: 3, algorithm: { type: "fhGraph", scale: 1.8, curvature: 1, concavity: 1 } });
  expect(useAppStore.getState().selectedSegment).toBe(null);
  expect(useAppStore.getState().canUndo).toBe(true);
});

it("commits a double-click rename once and lets Escape cancel the inline editor", async () => {
  const user = userEvent.setup();
  render(<SegmentsPanel />);
  await user.dblClick(screen.getByText("r2"));
  const field = screen.getByRole("textbox", { name: "重命名" });
  await user.clear(field);
  await user.type(field, "Shell");
  mockInvoke.mockResolvedValueOnce(useAppStore.getState().segments.map(s => s.id === 2 ? { ...s, name: "Shell" } : s));
  await user.keyboard("{Enter}");
  expect(mockInvoke.mock.calls.filter(([cmd]) => cmd === "rename_segment").at(-1)).toEqual(["rename_segment", { segmentId: 2, name: "Shell" }]);
  const sent = mockInvoke.mock.calls.length;
  await user.click(screen.getByRole("button", { name: "重命名" }));
  await user.keyboard("{Escape}");
  expect(mockInvoke.mock.calls.length).toBe(sent);
  expect(useAppStore.getState().segments.find(s => s.id === 2)?.name).toBe("Shell");
});

it("orders re-cut after accepted strokes and fences the viewport until the mesh returns", async () => {
  const { registerHistoryScheduler } = await import("../hooks/useHistory");
  const user = userEvent.setup();
  let proceed!: () => void, complete!: () => void;
  const priorStroke = new Promise<void>(r => { proceed = r; });
  const cut = new Promise<void>(r => { complete = r; });
  const unregister = registerHistoryScheduler(async job => { await priorStroke; await job(); });
  try {
    render(<SegmentsPanel />);
    await user.click(screen.getByText("r3"));
    await user.click(screen.getByRole("button", { name:"再切" }));
    const doCut = vi.fn(async () => { await cut; return {segments:[],segmentLabels:[]}; });
    mockInvoke.mockImplementationOnce(doCut);
    await user.click(screen.getByRole("button", { name:"重新切分" }));
    expect(doCut).not.toHaveBeenCalled();
    await act(async () => { proceed(); });
    expect(doCut).toHaveBeenCalledOnce();
    expect(useAppStore.getState().isLoading).toBe(true);
    await act(async () => { complete(); });
    expect(useAppStore.getState().isLoading).toBe(false);
  } finally {
    unregister();
    await act(async () => { proceed(); complete(); });
  }
});

it("closes a pending merge preview safely when a brush appends faces", async () => {
  const { meshData } = useAppStore.getState();
  const mesh = {vertices:[0,0,0,1,0,0,0,1,0], faces:[0,1,2], segmentLabels:[1], faceCount:1,
    segments:[], faceColors:[255,255,255,255], bbox:{min:[0,0,0],max:[1,1,0]} };
  useAppStore.setState({meshData:mesh as typeof meshData, selectedSegment:1,mergePicked:[1,2]});
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  const open = HTMLDialogElement.prototype.showModal;
  const close = HTMLDialogElement.prototype.close;
  HTMLDialogElement.prototype.showModal = vi.fn();
  HTMLDialogElement.prototype.close = vi.fn();
  try {
    const {container} = render(<SegmentsPanel/>);
    fireEvent.click(screen.getByRole("button",{name:"预览合并"}));
    await waitFor(() => expect(container.querySelector(".cut-apply")).toBeTruthy());
    act(() => useAppStore.setState({meshData:{...mesh,faceCount:2,faces:[0,1,2,0,1,2],segmentLabels:[1,1]} as typeof meshData}));
    expect(container.querySelector(".region-preview")).toBeNull();
  } finally {
    vi.unstubAllGlobals();
    HTMLDialogElement.prototype.showModal = open;
    HTMLDialogElement.prototype.close = close;
    act(() => useAppStore.setState({meshData}));
  }
});

it("cancels just the in-flight crease preview when the dialog closes", async () => {
  const { RegionPreview } = await import("./SegmentsPanel/RegionPreview");
  const { meshData } = useAppStore.getState();
  const mesh = { segmentLabels:[1] } as NonNullable<typeof meshData>;
  const open = HTMLDialogElement.prototype.showModal, close = HTMLDialogElement.prototype.close;
  HTMLDialogElement.prototype.showModal = vi.fn();
  HTMLDialogElement.prototype.close = vi.fn();
  let release!: () => void;
  mockInvoke.mockImplementationOnce(async (cmd, args) => {
    calls.push({cmd, args});
    await new Promise<void>(resolve => { release = resolve; });
    return {};
  });
  try {
    const { unmount } = render(<RegionPreview request={{selected:[1],angle:30,apply:vi.fn()}} mesh={mesh} close={vi.fn()}/>);
    await waitFor(() => expect(calls.some(x => x.cmd === "preview_region_cut")).toBe(true));
    const args = calls.find(x => x.cmd === "preview_region_cut")!.args as {jobId:number};
    unmount();
    expect(args.jobId).toBeGreaterThan(0);
    expect(calls.filter(x => x.cmd === "cancel_region_preview").map(x => x.args)).toEqual([{jobId:args.jobId}]);
  } finally {
    release?.();
    HTMLDialogElement.prototype.showModal = open;
    HTMLDialogElement.prototype.close = close;
  }
});
