import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import { useAppStore } from "../../store/appStore";
import { PaintTool } from "../../types/mesh";
import { usePaintTool } from "../../hooks/usePaintTool";
import { BrushSettings } from "./BrushSettings";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => ({ updatedFaces: [], updatedColors: [] })) }));

beforeEach(() => useAppStore.setState({
  activeTabId: 1, activeTool: PaintTool.Brush, language: "en", brushRadius: 2,
}));
afterEach(() => {
  cleanup();
  useAppStore.setState(useAppStore.getInitialState());
  vi.clearAllMocks();
});

function radius() {
  return screen.getByRole("textbox", { name: "Radius (mm)" }) as HTMLInputElement;
}

it("commits an exact radius before the first canvas pointerdown, without needing Enter", async () => {
  const user = userEvent.setup();
  render(<><BrushSettings /><canvas data-testid="model" /></>);
  const brush = radius();
  await user.click(brush);
  await user.keyboard("9.53");
  expect(useAppStore.getState().brushRadius).toBe(2);
  let atPress = 0;
  const canvas = screen.getByTestId("model");
  canvas.addEventListener("pointerdown", () => { atPress = useAppStore.getState().brushRadius; });
  fireEvent.pointerDown(canvas);
  expect(atPress).toBe(9.53);
  expect((screen.getByRole("slider", { name: "Radius" }) as HTMLInputElement).valueAsNumber).toBe(atPress);
  expect(document.activeElement).not.toBe(brush);
});

it("takes decimal commas and distinguishes commit, cancellation and IME confirmation", async () => {
  const user = userEvent.setup();
  render(<BrushSettings />);
  await user.click(radius());
  await user.keyboard("7,25");
  fireEvent.keyDown(radius(), { key: "Enter", isComposing: true });
  expect(useAppStore.getState().brushRadius).toBe(2);
  await user.keyboard("{Enter}");
  expect(useAppStore.getState().brushRadius).toBe(7.25);
  await user.click(radius());
  await user.keyboard("38{Escape}");
  expect(useAppStore.getState().brushRadius).toBe(7.25);
  expect(radius().value).toBe("7.25");
});

it("rejects invalid drafts and restores the last radius on blur", () => {
  render(<BrushSettings />);
  for (const value of ["", "0.49", "200.01", "Infinity", "1e2", "3.456", "7.8mm"]) {
    const box = radius();
    act(() => box.focus());
    fireEvent.change(box, {target: {value}});
    fireEvent.keyDown(box, {key: "Enter"});
    expect(box.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(box);
    act(() => box.blur());
    expect(radius().value).toBe("2.0");
    expect(useAppStore.getState().brushRadius).toBe(2);
  }
});

it("blocks a model press while the value is invalid and lets Escape restore painting", async () => {
  const user = userEvent.setup();
  render(<><BrushSettings /><div className="model-canvas"><canvas data-testid="model" /></div></>);
  const canvas = screen.getByTestId("model");
  const paint = vi.fn();
  canvas.addEventListener("pointerdown", paint);
  await user.click(radius());
  await user.keyboard("3.456{Enter}");
  await user.click(canvas);
  expect(paint).not.toHaveBeenCalled();
  expect(document.activeElement).toBe(radius());
  expect(screen.getByRole("alert")).toBeTruthy();
  await user.keyboard("{Escape}");
  await user.click(canvas);
  expect(paint).toHaveBeenCalledTimes(1);
});

it("keeps the input node through wheel updates without displaying floating point noise", () => {
  render(<BrushSettings />);
  const node = radius();
  for (let i = 0; i < 60; i++)
    act(() => useAppStore.getState().setBrushRadius(4.37 + i * 0.02));
  expect(radius()).toBe(node);
  expect(node.value).toBe("5.55");
});

it("never rounds an untouched value or replays a stale edit over wheel, history or tab changes", () => {
  useAppStore.setState({brushRadius: 9.531});
  render(<BrushSettings />);
  act(() => { radius().focus(); radius().blur(); });
  expect(useAppStore.getState().brushRadius).toBe(9.531);
  for (const patch of [{brushRadius: 2.25}, {tabEpoch: 123}, {activeTool: PaintTool.Eraser}]) {
    const old = radius();
    act(() => old.focus());
    fireEvent.change(old, {target:{value:"47"}});
    act(() => useAppStore.setState(patch));
    fireEvent.blur(old);
    expect(useAppStore.getState().brushRadius).toBe(2.25);
    expect(radius().value).toBe("2.25");
  }
});

it("retains half-millimetre slider keys, with finer arrow steps in the numeric field", async () => {
  const user = userEvent.setup();
  render(<BrushSettings />);
  const slider = screen.getByRole("slider", {name:"Radius"});
  fireEvent.keyDown(slider, {key:"ArrowRight"});
  expect(useAppStore.getState().brushRadius).toBe(2.5);
  await user.click(radius());
  await user.keyboard("{ArrowUp}{Enter}");
  expect(useAppStore.getState().brushRadius).toBe(2.6);
});

it("applies the radius captured at enqueue to an ordinary brush waiting on another edit", async () => {
  const {result} = renderHook(() => usePaintTool());
  const paint = result.current.paintFace;
  act(() => useAppStore.getState().setBrushRadius(19));
  await paint(12, { radius: 9.53 });
  expect(invoke).toHaveBeenCalledWith("brush_paint", expect.objectContaining({centerFace: 12, radius: 9.53}));
});
