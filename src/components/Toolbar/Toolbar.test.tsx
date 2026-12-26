import { listen } from "@tauri-apps/api/event";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { useAppStore } from "../../store/appStore";
import { PaintTool } from "../../types/mesh";
import { Toolbar } from "./Toolbar";

it("shows a favorite only once and leaves it accessible when the group closes", () => {
  useAppStore.setState({ pinnedTools: [PaintTool.Brush], compactTools: true });
  const {container} = render(<Toolbar onProjection={vi.fn()} />);
  expect(container.querySelectorAll('button[aria-keyshortcuts="B"]')).toHaveLength(1);
  expect(container.querySelector('.tool-favorites button[aria-keyshortcuts="B"]')).toBeTruthy();
  act(() => useAppStore.setState({ pinnedTools: [], compactTools: false }));
});

vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async () => () => {}),
}));

beforeEach(() => {
  useAppStore.setState({ language: "en", activeTool: PaintTool.View, isLoaded: false, isLoading: false, importBusy: false, saveBusy: false });
});

it("reveals the real projection button on demand without opening the editor", () => {
  const open = vi.fn();
  const app = render(<Toolbar onProjection={open} projectionRequest={0} />);
  expect(screen.queryByRole("button", { name: "Image projection" })).toBeNull();
  app.rerender(<Toolbar onProjection={open} projectionRequest={1} />);
  expect(screen.getByRole("button", { name: "Image projection" })).toBeTruthy();
  expect(open).not.toHaveBeenCalled();
});

it("explains why projection is unavailable when hovering over its disabled button", () => {
  render(<Toolbar onProjection={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: "Surface" }));
  const button = screen.getByRole<HTMLButtonElement>("button", { name: "Image projection" });
  expect(button.disabled).toBe(true);
  fireEvent.pointerEnter(button.parentElement!);
  expect(screen.getByRole("tooltip").textContent).toContain("Import a model first.");
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("describes projection on keyboard focus and dismisses the tooltip when activated", () => {
  useAppStore.setState({ language: "zh", isLoaded: true });
  const onProjection = vi.fn();
  render(<Toolbar onProjection={onProjection} />);
  fireEvent.click(screen.getByRole("button", { name: "表面定制" }));
  const button = screen.getByRole("button", { name: "图片投影" });
  fireEvent.focus(button);
  expect(screen.getByRole("tooltip").textContent).toContain("局部投影或整件平铺");
  fireEvent.click(button);
  expect(onProjection).toHaveBeenCalledOnce();
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("keeps browsing groups independent of the active canvas tool", () => {
  useAppStore.setState({ isLoaded: true, activeTool: PaintTool.Brush });
  render(<Toolbar onProjection={vi.fn()} />);
  const paint = screen.getByRole("button", { name: "Paint tools" });
  expect(screen.getByRole("button", { name: "Brush" }).getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(paint);
  expect(screen.queryByRole("button", { name: "Brush" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Region tools" }));
  expect(useAppStore.getState().activeTool).toBe(PaintTool.Brush);
  fireEvent.click(screen.getByRole("button", { name: "Lasso" }));
  expect(useAppStore.getState().activeTool).toBe(PaintTool.Lasso);
  expect(paint.getAttribute("aria-expanded")).toBe("false");
});

it("keeps both native progress subscriptions live while groups are browsed", async () => {
  const unlisten = vi.fn();
  vi.mocked(listen).mockClear().mockResolvedValue(unlisten);
  const { unmount } = render(<Toolbar onProjection={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: "Region tools" }));
  fireEvent.click(screen.getByRole("button", { name: "Lasso" }));
  expect(vi.mocked(listen).mock.calls.map(([topic]) => topic)).toEqual(["import-progress", "segment-progress"]);
  const [onImport, onSegment] = vi.mocked(listen).mock.calls.map(([, handler]) => handler);
  act(() => onImport({ event: "import-progress", id: 1, payload: { progress: 40, stage: "decode" } }));
  expect(useAppStore.getState()).toMatchObject({ loadingKind: "import", importProgress: 40, importStage: "decode" });
  act(() => onSegment({ event: "segment-progress", id: 2, payload: { progress: 60, stage: "fuse" } }));
  expect(useAppStore.getState()).toMatchObject({ loadingKind: "segment", segmentProgress: 60, segmentStage: "fuse" });
  unmount();
  await vi.waitFor(() => expect(unlisten).toHaveBeenCalledTimes(2));
});

it("retains the disabled-tool reason when keyboard focus scrolls its group into view", () => {
  render(<Toolbar onProjection={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: "Surface" }));
  const wrapper = screen.getByRole("group", { name: "Image projection" });
  act(() => wrapper.focus());
  fireEvent.scroll(screen.getByRole("navigation"));
  expect(screen.getByRole("tooltip").textContent).toContain("Import a model first.");
});

it("shows a shortcut-selected tool even when its group was collapsed", () => {
  render(<Toolbar onProjection={vi.fn()} />);
  expect(screen.queryByRole("button", { name: "Lasso" })).toBeNull();
  fireEvent.keyDown(window, { key: "l" });
  expect(screen.getByRole("button", { name: "Lasso" }).getAttribute("aria-pressed")).toBe("true");
  expect(useAppStore.getState().activeTool).toBe(PaintTool.Lasso);
  fireEvent.keyDown(window, { key: "b", ctrlKey: true });
  expect(useAppStore.getState().activeTool).toBe(PaintTool.Lasso);
});
