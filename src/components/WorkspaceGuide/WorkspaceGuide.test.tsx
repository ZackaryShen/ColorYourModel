import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useAppStore } from "../../store/appStore";
import { PaintTool, type MeshData } from "../../types/mesh";
import { PartitionEntry } from "../Viewport/PartitionEntry";
import { StatusBar } from "../StatusBar/StatusBar";
import { PreferencesDialog } from "../PreferencesDialog/PreferencesDialog";
import { WorkspaceGuide } from "./WorkspaceGuide";

const mesh: MeshData = {
  vertices: [0, 0, 0, 1, 0, 0, 0, 1, 0], faces: [0, 1, 2], faceColors: [138, 138, 138, 255],
  segmentLabels: [], segments: [], bbox: { min: [0, 0, 0], max: [1, 1, 0] }, faceCount: 1,
};
const tour = () => screen.queryByRole("region", { name: "工作台导览" });
const tip = () => screen.queryByRole("region", { name: "工作台提示" });
const tick = (ms: number) => act(() => vi.advanceTimersByTime(ms));

beforeEach(() => {
  vi.useFakeTimers();
  useAppStore.setState({ ...useAppStore.getInitialState(), language: "zh", guideEnabled: true, guideSeen: [] });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

it("walks through the actual tools without focusing a control or changing the plate, and runs once", () => {
  const before = document.activeElement;
  const app = render(<WorkspaceGuide blocked={false} replayKey={0} />);
  expect(tour()).toBeTruthy();
  expect(document.activeElement).toBe(before);
  for (const heading of ["先分区", "智能笔", "点涂", "图片映射"]) {
    expect(screen.getByRole("heading").textContent).toContain(heading);
    if (heading !== "图片映射") fireEvent.click(screen.getByRole("button", { name: "下一步" }));
  }
  fireEvent.click(screen.getByRole("button", { name: "知道了" }));
  expect(tour()).toBeNull();
  expect(useAppStore.getState().activeTool).toBe(PaintTool.View);
  expect(useAppStore.getState().meshData).toBeNull();
  app.unmount();
  render(<WorkspaceGuide blocked={false} replayKey={0} />);
  expect(tour()).toBeNull();
});

it.each([["智能笔细调", PaintTool.SmartBrush], ["直接上色", PaintTool.Fill]] as const)(
  "follows the first import through partitioning and activates %s", (label, tool) => {
    render(<><PartitionEntry /><WorkspaceGuide blocked={false} replayKey={0} /></>);
    act(() => useAppStore.setState({ importBusy: true }));
    act(() => useAppStore.getState().setMeshData({ ...mesh, tabId: 8 }));
    act(() => useAppStore.setState({ importBusy: false }));
    expect(tour()?.textContent).toContain("一键分区");
    act(() => useAppStore.getState().setSegments([{ id: 0, name: "Region 1", faceCount: 1, color: null }]));
    act(() => useAppStore.getState().requestSegmentViewHint());
    fireEvent.click(screen.getByRole("button", { name: label }));
    expect(useAppStore.getState().activeTool).toBe(tool);
    expect(useAppStore.getState().segmentViewHint).toBe(false);
    expect(tour()?.textContent).toContain(tool === PaintTool.Fill ? "点涂整个分区" : "用智能笔沿边界画");
    act(() => useAppStore.getState().setMeshData({ ...mesh, tabId: 9 }));
    expect(tour()).toBeNull();
  },
);

it("focuses a manual replay once and returns to its opener on Escape", () => {
  useAppStore.setState({ guideEnabled: false });
  const app = render(<><button>偏好设置</button><WorkspaceGuide blocked={false} replayKey={0} /></>);
  const opener = screen.getByText("偏好设置");
  opener.focus();
  app.rerender(<><button>偏好设置</button><WorkspaceGuide blocked={false} replayKey={1} /></>);
  const next = screen.getByRole("button", { name: "下一步" });
  expect(document.activeElement).toBe(next);
  fireEvent.keyDown(next, { key: "Escape" });
  expect(tour()).toBeNull();
  expect(document.activeElement).toBe(opener);
});

it("returns to the status button when the platform dispatches a click without focusing it", () => {
  useAppStore.setState({ guideEnabled: false });
  const status = <StatusBar onOpenPreferences={() => {}} />;
  const app = render(<>{status}<WorkspaceGuide blocked={false} replayKey={0} /></>);
  const opener = screen.getByRole("button", { name: "偏好设置" });
  fireEvent.click(opener);
  expect(document.activeElement).toBe(opener);
  app.rerender(<>{status}<WorkspaceGuide blocked={true} replayKey={0} />
    <PreferencesDialog onClose={() => {}} onReplayGuide={() => {}} /></>);
  expect(opener.isConnected).toBe(true);
  screen.getByRole("button", { name: "重看上色引导" }).focus();
  app.rerender(<>{status}<WorkspaceGuide blocked={false} replayKey={1} /></>);
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "下一步" }));
  fireEvent.click(screen.getByRole("button", { name: "贴图" }));
  fireEvent.click(screen.getByRole("button", { name: "知道了" }));
  expect(document.activeElement).toBe(opener);
});

it("waits to show a requested replay and leaves automatic tips disabled afterwards", () => {
  useAppStore.setState({ guideEnabled: false, guideSeen: ["workspace-tour"] });
  const app = render(<WorkspaceGuide blocked={true} replayKey={0} />);
  app.rerender(<WorkspaceGuide blocked={true} replayKey={1} />);
  expect(tour()).toBeNull();
  app.rerender(<WorkspaceGuide blocked={false} replayKey={1} />);
  expect(tour()).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "跳过" }));
  app.rerender(<WorkspaceGuide blocked={false} replayKey={1} />);
  expect(tour()).toBeNull();
  expect(useAppStore.getState().guideEnabled).toBe(false);
  app.rerender(<WorkspaceGuide blocked={false} replayKey={2} />);
  expect(tour()).toBeTruthy();
});

it("gives the next plate its own quiet period and never resurfaces a dismissed tip", () => {
  useAppStore.setState({ guideSeen: ["workspace-tour"], meshData: mesh, isLoaded: true, activeTabId: 1 });
  render(<><PartitionEntry /><WorkspaceGuide blocked={false} replayKey={0} /></>);
  tick(9000);
  expect(tip()).toBeNull();
  act(() => useAppStore.setState({ activeTabId: 2, tabEpoch: 1 }));
  tick(2000);
  expect(tip()).toBeNull();
  tick(9000);
  expect(tip()?.textContent).toContain("分区");
  fireEvent.click(screen.getByRole("button", { name: "关闭提示" }));
  tick(120000);
  expect(tip()).toBeNull();
});

it("withholds suggestions during lasso drafts and native tasks, then offers a matching fill tip", () => {
  useAppStore.setState({
    guideSeen: ["workspace-tour"], meshData: mesh, isLoaded: true, activeTabId: 1, activeTool: PaintTool.Lasso,
    undoLassoPoint: () => {}, segments: [{ id: 3, color: null, name: "shell", faceCount: 1 }],
  });
  render(<WorkspaceGuide blocked={false} replayKey={0} />);
  tick(15000);
  expect(tip()).toBeNull();
  act(() => useAppStore.setState({ activeTool: PaintTool.Fill, undoLassoPoint: null, isLoading: true }));
  tick(15000);
  expect(tip()).toBeNull();
  act(() => useAppStore.setState({ isLoading: false }));
  tick(11000);
  expect(tip()?.textContent).toContain("填充");
  fireEvent.click(screen.getByRole("button", { name: "不再提示" }));
  expect(useAppStore.getState().guideEnabled).toBe(false);
  act(() => useAppStore.setState({ meshData: { ...mesh, texturePainting: true }, tabEpoch: 2 }));
  tick(120000);
  expect(tip()).toBeNull();
});

it("pauses for a menu without consuming the first-run guide, and resumes the same step", async () => {
  const menu = document.createElement("div");
  menu.setAttribute("role", "menu");
  document.body.append(menu);
  render(<WorkspaceGuide blocked={false} replayKey={0} />);
  expect(tour()).toBeNull();
  expect(useAppStore.getState().guideSeen).toEqual([]);
  await act(async () => menu.remove());
  fireEvent.click(screen.getByRole("button", { name: "下一步" }));
  await act(async () => document.body.append(menu));
  expect(tour()).toBeNull();
  await act(async () => menu.remove());
  expect(screen.getByRole("heading").textContent).toContain("智能笔");
});

it("does not schedule tips on an empty plate and cleans up pending timers on unmount", () => {
  useAppStore.setState({ guideSeen: ["workspace-tour"] });
  const app = render(<WorkspaceGuide blocked={false} replayKey={0} />);
  tick(120000);
  expect(tip()).toBeNull();
  act(() => useAppStore.setState({ isLoaded: true, meshData: mesh, activeTabId: 2 }));
  app.unmount();
  tick(120000);
  expect(useAppStore.getState().guideSeen).toEqual(["workspace-tour"]);
});

it("replays on request with a lasso draft intact and preserves the active plate", () => {
  const undoLassoPoint = vi.fn();
  useAppStore.setState({ activeTabId: 7, activeTool: PaintTool.Lasso, undoLassoPoint, guideSeen: ["workspace-tour"] });
  const app = render(<WorkspaceGuide blocked={false} replayKey={0} />);
  app.rerender(<WorkspaceGuide blocked={false} replayKey={1} />);
  expect(tour()).toBeTruthy();
  expect(useAppStore.getState()).toMatchObject({ activeTabId: 7, activeTool: PaintTool.Lasso, undoLassoPoint });
  expect(undoLassoPoint).not.toHaveBeenCalled();
});

it("installs no observer or timer when tips are off and disconnects both when switched off mid-delay", () => {
  useAppStore.setState({ guideEnabled: false, guideSeen: ["workspace-tour"], activeTabId: 4, isLoaded: true, meshData: mesh });
  const observe = vi.spyOn(MutationObserver.prototype, "observe");
  const disconnect = vi.spyOn(MutationObserver.prototype, "disconnect");
  try {
    render(<WorkspaceGuide blocked={false} replayKey={0} />);
    expect(observe).not.toHaveBeenCalled();
    tick(0); // Flush jsdom storage events from the preference write.
    expect(vi.getTimerCount()).toBe(0);
    act(() => useAppStore.getState().setGuideEnabled(true));
    expect(observe).toHaveBeenCalledOnce();
    tick(0);
    expect(vi.getTimerCount()).toBe(1);
    act(() => useAppStore.getState().setGuideEnabled(false));
    expect(disconnect).toHaveBeenCalledOnce();
    tick(0);
    expect(vi.getTimerCount()).toBe(0);
  } finally {
    observe.mockRestore();
    disconnect.mockRestore();
  }
});

it.each([{ faceColors: [24, 128, 205, 255] }, { hasGradientPaint: true }])(
  "only suggests Partition model if the real canvas action is available", (properties) => {
    useAppStore.setState({ guideSeen: ["workspace-tour"], isLoaded: true, activeTabId: 1, meshData: { ...mesh, ...properties } });
    render(<><PartitionEntry /><WorkspaceGuide blocked={false} replayKey={0} /></>);
    expect(screen.queryByRole("button", { name: "一键分区" })).toBeNull();
    tick(12000);
    expect(tip()).toBeNull();
    expect(useAppStore.getState().guideSeen).not.toContain("workspace-tip-partition");
  },
);

it("spaces different suggestions apart and lets focused readers finish", () => {
  useAppStore.setState({
    guideSeen: ["workspace-tour"], meshData: mesh, isLoaded: true, activeTabId: 2,
    segments: [{ id: 1, color: null, name: "top", faceCount: 1 }],
  });
  render(<WorkspaceGuide blocked={false} replayKey={0} />);
  tick(10000);
  expect(tip()?.textContent).toContain("智能笔");
  const close = screen.getByRole("button", { name: "关闭提示" });
  act(() => close.focus());
  tick(22000);
  expect(tip()).toBeTruthy();
  fireEvent.click(close);
  act(() => useAppStore.setState({ activeTool: PaintTool.Fill }));
  tick(37000);
  expect(tip()).toBeNull();
  tick(1000);
  expect(tip()?.textContent).toContain("填充");
  tick(21000);
  expect(tip()).toBeNull();
});
