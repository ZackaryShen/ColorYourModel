import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { useAppStore } from "../../store/appStore";
import { Toolbar } from "./Toolbar";

vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async () => () => {}),
}));

beforeEach(() => {
  useAppStore.setState({ language: "en", isLoaded: false, isLoading: false, importBusy: false, saveBusy: false });
});

it("explains why projection is unavailable when hovering over its disabled button", () => {
  render(<Toolbar onImport={vi.fn()} onProjection={vi.fn()} />);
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
  render(<Toolbar onImport={vi.fn()} onProjection={onProjection} />);
  const button = screen.getByRole("button", { name: "图片投影" });
  fireEvent.focus(button);
  expect(screen.getByRole("tooltip").textContent).toContain("局部投影或整件平铺");
  fireEvent.click(button);
  expect(onProjection).toHaveBeenCalledOnce();
  expect(screen.queryByRole("tooltip")).toBeNull();
});
