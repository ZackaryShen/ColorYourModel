import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { useAppStore } from "../../store/appStore";
import { ColorPanel } from "./ColorPanel";
import { subscribeColorDrag, type ColorDragEvent } from "./colorDrag";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => []) }));

beforeEach(() => {
  useAppStore.setState({
    language: "en", paletteCollapsed: false, currentColor: [255, 0, 0, 255],
    meshData: null, tooltipsEnabled: true, lastExportSelection: null,
  });
});

it("previews HEX, RGB and HSV locally, cancels with Esc and recalls the preceding colour after collapse", async () => {
  const user = userEvent.setup();
  render(<ColorPanel />);
  const trigger = screen.getByLabelText("Custom colour");
  await user.click(trigger);
  fireEvent.change(screen.getByLabelText("HEX"), { target: { value: "#00ff00" } });
  expect(screen.getByLabelText("H")).toHaveProperty("value", "120");
  expect(screen.getByLabelText("G")).toHaveProperty("value", "255");
  fireEvent.change(screen.getByLabelText("HEX"), { target: { value: "#xyz" } });
  expect(screen.getByRole("button", { name: "Apply" })).toHaveProperty("disabled", true);
  await user.keyboard("{Escape}");
  expect(document.activeElement).toBe(trigger);
  await user.click(trigger);
  fireEvent.change(screen.getByLabelText("H"), { target: { value: "240" } });
  expect(screen.getByLabelText("HEX")).toHaveProperty("value", "#0000FF");
  expect(useAppStore.getState().currentColor).toEqual([255, 0, 0, 255]);
  await user.click(screen.getByRole("button", { name: "Apply" }));
  expect(useAppStore.getState().currentColor).toEqual([0, 0, 255, 255]);
  await user.click(screen.getByRole("button", { name: "Collapse palette" }));
  await user.click(screen.getByRole("button", { name: "Expand palette" }));
  await user.click(screen.getByLabelText("Custom colour"));
  await user.click(within(screen.getByRole("group", { name: "Recent colours" })).getByRole("button", { name: "#FF0000" }));
  expect(screen.getByLabelText("HEX")).toHaveProperty("value", "#FF0000");
});

it("shows saved filament names as export history only and respects tooltip preferences", async () => {
  useAppStore.setState({ lastExportSelection: { filamentNames: ["PLA", "PLA", "PETG"] } });
  const user = userEvent.setup();
  render(<ColorPanel />);
  await user.hover(screen.getByRole("button", { name: "Red" }));
  expect(screen.getByRole("tooltip").textContent).toContain("#FF0000");
  expect(screen.getByRole("tooltip").textContent).toContain("Last export · PLA, PETG");
  await user.unhover(screen.getByRole("button", { name: "Red" }));
  expect(screen.queryByRole("tooltip")).toBeNull();
  act(() => useAppStore.setState({ tooltipsEnabled: false }));
  await user.hover(screen.getByRole("button", { name: "Blue" }));
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("toggles the same picker when clicking the current HEX label twice", async () => {
  render(<ColorPanel />);
  const user = userEvent.setup();
  const value = screen.getByText("#FF0000");
  await user.click(value);
  expect(screen.getByRole("dialog")).toBeTruthy();
  await user.click(value);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("retains the selected hue on grey and validates numeric edits before applying", async () => {
  render(<ColorPanel />);
  const user = userEvent.setup();
  await user.click(screen.getByLabelText("Custom colour"));
  const change = (key: string, value: string) => fireEvent.change(screen.getByLabelText(key), { target: { value } });
  change("System picker", "#ffffff");
  change("H", "180");
  change("S", "100");
  expect(screen.getByLabelText("HEX")).toHaveProperty("value", "#00FFFF");
  change("R", "256");
  expect(screen.getByRole("button", { name: "Apply" })).toHaveProperty("disabled", true);
  change("R", "19");
  await user.click(screen.getByRole("button", { name: "Apply" }));
  expect(useAppStore.getState().currentColor).toEqual([19, 255, 255, 255]);
});

it("distinguishes a click from a captured drag and suppresses selection after drop or cancellation", async () => {
  const user = userEvent.setup();
  const moves: ColorDragEvent[] = [];
  const remove = subscribeColorDrag(event => moves.push(event));
  try {
    render(<ColorPanel />);
    const black = screen.getByRole("button", { name: "Black" });
    const drag = async () => user.pointer([
      { target: black, keys: "[MouseLeft>]", coords: { clientX: 80, clientY: 180 } },
      { target: black, coords: { clientX: 80, clientY: 178 } },
      { target: black, coords: { clientX: 75, clientY: 110 } },
    ]);
    await drag();
    await user.keyboard("{Escape}");
    await user.pointer("[/MouseLeft]");
    expect(moves.map(e => e.phase)).toEqual(["start", "cancel"]);
    await drag();
    await user.pointer("[/MouseLeft]");
    expect(moves.at(-1)).toMatchObject({ phase: "drop", color: "#000000", colorIndex: 1, clientY: 110 });
    expect(useAppStore.getState().currentColor).toEqual([255, 0, 0, 255]);
    await user.click(black);
    expect(useAppStore.getState().currentColor).toEqual([0, 0, 0, 255]);
  } finally { remove(); }
});
