import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { useAppStore } from "../../store/appStore";
import { PaintTool } from "../../types/mesh";
import { ColorPanel } from "./ColorPanel";

const { invoke } = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke }));

const stops = [[235, 65, 75, 255], [0, 176, 240, 255], [255, 255, 0, 255]];

beforeEach(() => {
  useAppStore.setState({
    language: "zh",
    paletteCollapsed: false,
    activeTabId: 7,
    activeTool: PaintTool.View,
    gradientEnabled: false,
    paintSourceHoverFaces: null,
    meshData: {
      vertices: [], faces: [],
      faceColors: [235, 65, 75, 255, 20, 129, 204, 255],
      faceCount: 2, segmentLabels: [0, 0], segments: [],
      bbox: { min: [0, 0, 0], max: [1, 1, 1] },
    },
  });
  invoke.mockReset();
  invoke.mockImplementation(async (command) => {
    if (command === "paint_source_groups") return [{ stops, faces: 2 }];
    if (command === "paint_source_faces") return [0, 1];
    return [];
  });
});

it("browses AMS without changing colour until activation and leaves the group with one Tab", async () => {
  const user = userEvent.setup();
  useAppStore.setState({ currentColor: [255, 255, 255, 255] });
  render(<ColorPanel />);
  const white = screen.getByRole("button", { name: "白色" });
  const black = screen.getByRole("button", { name: "黑色" });
  await user.click(white);
  await user.keyboard("{ArrowRight}");
  expect(document.activeElement).toBe(black);
  expect(white.getAttribute("aria-pressed")).toBe("true");
  await user.keyboard("{Enter}");
  expect(black.getAttribute("aria-pressed")).toBe("true");
  await user.keyboard("{ArrowLeft} ");
  expect(white.getAttribute("aria-pressed")).toBe("true");
  await user.tab();
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "已用颜色" }));
  await user.tab({ shift: true });
  expect(document.activeElement).toBe(white);
});

it("shows a multi-stop ramp under painted colours and reuses it as a gradient", async () => {
  render(<ColorPanel />);
  fireEvent.click(screen.getByRole("button", { name: "颜色管理" }));
  const swatch = await screen.findByRole("button", { name: /渐变绘制的 2 面/ });
  expect(screen.getByText("绘制颜色")).toBeTruthy();
  fireEvent.mouseEnter(swatch);
  await waitFor(() => expect(useAppStore.getState().paintSourceHoverFaces).toEqual([0, 1]));
  expect(invoke).toHaveBeenCalledWith("paint_source_faces", { stops, tabId: 7 });
  fireEvent.click(swatch);
  expect(useAppStore.getState()).toMatchObject({
    activeTool: PaintTool.Brush,
    gradientEnabled: true,
    gradientStops: stops,
  });
});

it("cancels hover results that arrive after an undo changed paint ownership", async () => {
  let finishHover: ((faces: number[]) => void) | undefined;
  invoke.mockImplementation(async (command) => {
    if (command === "paint_source_groups") return [{ stops, faces: 2 }];
    if (command === "paint_source_faces") return new Promise(resolve => { finishHover = resolve; });
    return [];
  });
  render(<ColorPanel />);
  fireEvent.click(screen.getByRole("button", { name: "颜色管理" }));
  fireEvent.mouseEnter(await screen.findByRole("button", { name: /渐变绘制的 2 面/ }));
  await waitFor(() => expect(finishHover).toBeDefined());
  act(() => useAppStore.getState().setHistoryFlags(false, true));
  await act(async () => finishHover?.([0, 1]));
  expect(useAppStore.getState().paintSourceHoverFaces).toBeNull();
});

it("keeps AMS and custom colour available while used colours locate faces by keyboard", async () => {
  useAppStore.setState({ language: "en" });
  invoke.mockImplementation(async (command) => command === "used_colors" ? [
    { color: [12, 34, 56, 255], faces: 2, regions: 1, isDefault: false },
  ] : []);
  render(<ColorPanel />);
  const palette = screen.getByRole("group", { name: "AMS Palette" });
  expect(within(palette).getAllByRole("button")).toHaveLength(15);
  fireEvent.click(within(palette).getByRole("button", { name: "Black" }));
  expect(within(palette).getByRole("button", { name: "Black" }).getAttribute("aria-pressed")).toBe("true");
  fireEvent.change(screen.getByLabelText("Custom colour"), { target: { value: "#0c2238" } });
  expect(useAppStore.getState().currentColor).toEqual([12, 34, 56, 255]);
  fireEvent.click(screen.getByRole("button", { name: "Used colours" }));
  const swatch = await screen.findByRole("button", { name: /#0C2238 · 2 faces · 1 region/ });
  fireEvent.focus(swatch);
  expect(useAppStore.getState().usedColourHover).toEqual([12, 34, 56]);
  fireEvent.keyDown(swatch, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(useAppStore.getState().usedColourHover).toBeNull();
});

it("repaints a source group through its shaped-paint command and hands its faces back to the canvas", async () => {
  const source = [235, 65, 75, 255];
  const target = [0, 0, 0, 255];
  invoke.mockImplementation(async command => {
    if (command === "paint_source_groups") return [{ source, faces: 2 }];
    if (command === "replace_paint_source_shaped") return { updatedFaces: [1], updatedColors: [[22, 22, 22, 255]] };
    return [];
  });
  render(<ColorPanel />);
  fireEvent.click(screen.getByRole("button", { name: "颜色管理" }));
  const panel = screen.getByRole("dialog", { name: "颜色管理" });
  fireEvent.click(await within(panel).findByRole("button", { name: /画笔绘制的 2 面/ }));
  fireEvent.click(within(panel).getByRole("button", { name: "黑色" }));
  fireEvent.click(within(panel).getByRole("button", { name: "重涂这支笔迹" }));
  await waitFor(() => expect(useAppStore.getState().pendingPaintResult).toEqual({ faces: [1], colors: [[22, 22, 22, 255]] }));
  expect(invoke).toHaveBeenCalledWith("replace_paint_source_shaped", { from: source, to: target, tabId: 7 });
  fireEvent.click(within(panel).getByRole("button", { name: "替换颜色" }));
  expect(within(panel).getByRole("button", { name: "从" })).toBeTruthy();
});

it("prevents a saved gradient source from enabling gradient mode on a texture plate", async () => {
  useAppStore.setState({ meshData: { ...useAppStore.getState().meshData!, texturePainting: true } });
  render(<ColorPanel />);
  fireEvent.click(screen.getByRole("button", { name: "颜色管理" }));
  const swatch = await screen.findByRole("button", { name: /渐变绘制的 2 面/ });
  expect(swatch).toHaveProperty("disabled", true);
  fireEvent.click(swatch);
  expect(useAppStore.getState().gradientEnabled).toBe(false);
});

it("closes the colour manager, clears its hover and keeps the current colour and gradient through a keyboard collapse", async () => {
  useAppStore.setState({ language: "en", currentColor: [12, 34, 56, 255], gradientEnabled: true });
  const user = userEvent.setup();
  render(<ColorPanel />);
  const toggle = screen.getByRole("button", { name: "Collapse palette" });
  await user.click(screen.getByRole("button", { name: "Manage colours" }));
  const ramp = await screen.findByRole("button", { name: /faces painted with this gradient/ });
  await user.hover(ramp);
  await waitFor(() => expect(useAppStore.getState().paintSourceHoverFaces).toEqual([0, 1]));
  await user.click(toggle);
  expect(toggle).toHaveProperty("textContent", expect.stringContaining("#0C2238"));
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByRole("group", { name: "AMS Palette" })).toBeNull();
  expect(useAppStore.getState()).toMatchObject({ paletteCollapsed: true, gradientEnabled: true, paintSourceHoverFaces: null });
  expect(document.activeElement).toBe(toggle);
  await user.keyboard("{Enter}");
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  expect(screen.getByRole("group", { name: "AMS Palette" })).toBeTruthy();
  expect(screen.getByLabelText("Custom colour")).toHaveProperty("value", "#0c2238");
  await user.tab();
  expect(document.activeElement).toBe(screen.getByLabelText("Custom colour"));
});

it("opens the saved collapsed palette with Space on a new plate", async () => {
  useAppStore.setState({ paletteCollapsed: true });
  const user = userEvent.setup();
  render(<ColorPanel />);
  const toggle = screen.getByRole("button", { name: "展开色板" });
  await user.tab();
  expect(document.activeElement).toBe(toggle);
  expect(screen.queryByRole("button", { name: "颜色管理" })).toBeNull();
  await user.keyboard(" ");
  expect(useAppStore.getState().paletteCollapsed).toBe(false);
  expect(screen.getByRole("button", { name: "已用颜色" })).toBeTruthy();
});

it("identifies the active gradient in the compact dock and switches back to the solid colour on a texture plate", () => {
  useAppStore.setState({ paletteCollapsed: true, activeTool: PaintTool.Brush, gradientEnabled: true, currentColor: [12, 34, 56, 255] });
  useAppStore.getState().setGradientStops([[255, 0, 0, 255], [0, 176, 240, 255], [255, 255, 0, 255]]);
  render(<ColorPanel />);
  const toggle = screen.getByRole("button", { name: "展开色板" });
  expect(toggle.textContent).toContain("渐变 · 3 色");
  act(() => useAppStore.setState({ meshData: { ...useAppStore.getState().meshData!, texturePainting: true } }));
  expect(toggle.textContent).toContain("#0C2238");
  expect(toggle.textContent).not.toContain("渐变");
});

it("shows the active gradient, stages a solid colour, and only appends on explicit action", async () => {
  useAppStore.setState({activeTool:PaintTool.Brush, gradientEnabled:true, gradientStops:[[255,0,0,255],[0,0,255,255]]});
  const user=userEvent.setup();
  render(<ColorPanel/>);
  const button = screen.getByRole("button",{name:"编辑渐变"});
  await user.click(screen.getByRole("button",{name:"白色"}));
  expect(useAppStore.getState().gradientStops).toHaveLength(2);
  await user.click(screen.getByRole("button",{name:"在渐变末尾添加当前色"}));
  expect(useAppStore.getState().gradientStops[2]).toEqual([255,255,255,255]);
  await user.click(button);
  await user.click(screen.getByRole("button",{name:"反转渐变"}));
  expect(useAppStore.getState().gradientStops[0]).toEqual([255,255,255,255]);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(button);
  act(()=>useAppStore.getState().setActiveTool(PaintTool.Eraser));
  expect(screen.queryByRole("button",{name:"编辑渐变"})).toBeNull();
});
