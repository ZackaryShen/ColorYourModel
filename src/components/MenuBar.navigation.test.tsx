import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useAppStore } from "../store/appStore";
import { MenuBar } from "./MenuBar";

beforeEach(() => vi.stubGlobal("__APP_VERSION__", "test"));
afterEach(() => { cleanup(); useAppStore.setState(useAppStore.getInitialState()); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("moves between menus and returns focus to the active trigger on Escape", async () => {
  const user = userEvent.setup();
  useAppStore.setState({ language: "en" });
  render(<MenuBar onImport={vi.fn()} />);
  screen.getByRole("button", { name: "File" }).focus();
  await user.keyboard("{ArrowDown}");
  expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: /Import/ }));
  await user.keyboard("{End}");
  expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: /Quit/ }));
  await user.keyboard("{ArrowRight}");
  expect(document.activeElement).toBe(screen.getAllByRole("menuitem")[0]);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("menu")).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "View" }));
});

it("opens the shortcut reference through Help and restores focus when closed", async () => {
  const user = userEvent.setup();
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", { configurable: true, value: function(this: HTMLElement) { this.setAttribute("open", ""); } });
  useAppStore.setState({ language: "en" });
  render(<MenuBar onImport={vi.fn()} />);
  const help = screen.getByRole("button", { name: "Help" });
  help.focus();
  await user.keyboard("{ArrowDown}{Enter}");
  expect(screen.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Close" }));
  expect(document.activeElement).toBe(help);
  Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
});
