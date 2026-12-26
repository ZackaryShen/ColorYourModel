import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { invoke } from "@tauri-apps/api/core";
import { openUrl } from "@tauri-apps/plugin-opener";
import { afterEach, expect, it, vi } from "vitest";
import { useAppStore } from "../store/appStore";
import { PaintTool } from "../types/mesh";
import { Toolbar } from "./Toolbar/Toolbar";
import { MenuBar } from "./MenuBar";

vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));
vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));

afterEach(() => {
  cleanup();
  useAppStore.setState(useAppStore.getInitialState());
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it("opens the feedback form with the UI language, theme, and installed version", () => {
  vi.stubEnv("VITE_FEEDBACK_URL", "https://feedback.example.com/");
  vi.stubGlobal("__APP_VERSION__", "0.2.0");
  useAppStore.setState({ language: "zh", theme: "dark", meshData: null });
  render(<MenuBar onImport={vi.fn()} />);

  fireEvent.click(screen.getByRole("button", { name: "帮助" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "反馈问题…" }));

  expect(invoke).toHaveBeenCalledWith("open_feedback_window", {
    url: "https://feedback.example.com/?lang=zh&version=0.2.0&theme=dark",
    title: "提交反馈",
  });
  expect(openUrl).not.toHaveBeenCalled();
});

it("keeps a clearly labeled GitHub feedback link when the form is not configured", () => {
  vi.stubEnv("VITE_FEEDBACK_URL", "");
  useAppStore.setState({ language: "en", meshData: null });
  render(<MenuBar onImport={vi.fn()} />);

  fireEvent.click(screen.getByRole("button", { name: "Help" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Report on GitHub…" }));

  expect(openUrl).toHaveBeenCalledWith("https://github.com/ZackaryShen/ColorYourModel/issues/new/choose");
});

it("opens the official form from the always-visible button without a model loaded", () => {
  vi.stubEnv("VITE_FEEDBACK_URL", undefined);
  vi.stubGlobal("__APP_VERSION__", "0.2.0");
  useAppStore.setState({ language: "en", theme: "light", meshData: null });
  render(<MenuBar onImport={vi.fn()} />);

  fireEvent.click(screen.getByRole("button", { name: "Feedback", exact: true }));

  expect(invoke).toHaveBeenCalledWith("open_feedback_window", {
    url: "https://coloryourmodel-feedback.zackaryshen.workers.dev/?lang=en&version=0.2.0&theme=light",
    title: "Send feedback",
  });
  expect(openUrl).not.toHaveBeenCalled();
});

it("shows when the app could not open its feedback window", async () => {
  vi.stubEnv("VITE_FEEDBACK_URL", "https://feedback.example.com/");
  vi.stubGlobal("__APP_VERSION__", "0.2.0");
  vi.mocked(invoke).mockRejectedValueOnce(new Error("Feedback window unavailable"));
  useAppStore.setState({ language: "zh", statusMessage: "status.ready" });
  render(<MenuBar onImport={vi.fn()} />);

  fireEvent.click(screen.getByRole("button", { name: "反馈", exact: true }));

  await vi.waitFor(() => expect(useAppStore.getState().statusMessage).toMatch(/无法打开反馈窗口/));
});

it("exposes history and export commands in the header and retains file actions in the menu", () => {
  vi.stubEnv("VITE_FEEDBACK_URL", "");
  useAppStore.setState({ language: "en", meshData: null, canUndo: false, canRedo: false });
  const onImport = vi.fn();
  render(<MenuBar onImport={onImport} />);
  for (const name of ["Undo", "Redo", "Export"]) {
    expect(screen.getByRole<HTMLButtonElement>("button", { name, exact: true }).disabled).toBe(true);
  }
  fireEvent.click(screen.getByRole("button", { name: "File" }));
  expect(screen.getByRole("menuitem", { name: /Save as/i })).toBeTruthy();
  fireEvent.click(screen.getByRole("menuitem", { name: /Import/i }));
  expect(onImport).toHaveBeenCalledOnce();
});

it("targets header undo and redo at the current plate and opens the native-backed export options", async () => {
  vi.stubEnv("VITE_FEEDBACK_URL", "");
  const tabId = 42;
  const user = userEvent.setup();
  useAppStore.setState({
    language: "en", activeTabId: tabId, canUndo: true, canRedo: true,
    meshData: {
      tabId, vertices: [], faces: [], faceColors: [], segmentLabels: [], segments: [],
      faceCount: 0, bbox: { min: [0, 0, 0], max: [1, 1, 1] },
    },
  });
  render(<MenuBar onImport={vi.fn()} />);
  await user.click(screen.getByRole("button", { name: "Undo", exact: true }));
  await vi.waitFor(() => expect(invoke).toHaveBeenCalledWith("undo", { tabId }));
  await user.click(screen.getByRole("button", { name: "Redo", exact: true }));
  await vi.waitFor(() => expect(invoke).toHaveBeenCalledWith("redo", { tabId }));
  vi.mocked(invoke).mockResolvedValueOnce({ flat: [], gradientBySlotCount: {} }).mockResolvedValueOnce([]);
  await user.click(screen.getByRole("button", { name: "Export", exact: true }));
  expect(await screen.findByRole("dialog", { name: "Export Model" })).toBeTruthy();
  expect(invoke).toHaveBeenCalledWith("export_palette_preview", { mappingAware: true, tabId });
  expect(invoke).toHaveBeenCalledWith("list_export_presets");
});

it("undoes a lasso point first and explains why a saved edit cannot be redone yet", async () => {
  vi.stubEnv("VITE_FEEDBACK_URL", "");
  const undoLassoPoint = vi.fn();
  useAppStore.setState({ language: "en", activeTool: PaintTool.Lasso, undoLassoPoint, canUndo: false, canRedo: true });
  render(<MenuBar onImport={vi.fn()} />);
  const redo = screen.getByRole<HTMLButtonElement>("button", { name: "Redo", exact: true });
  expect(redo.disabled).toBe(true);
  expect(document.getElementById(redo.getAttribute("aria-describedby")!)?.textContent).toMatch(/lasso/i);
  fireEvent.click(screen.getByRole("button", { name: "Undo", exact: true }));
  expect(undoLassoPoint).toHaveBeenCalledOnce();
  expect(invoke).not.toHaveBeenCalledWith("undo", expect.anything());
});

it("uses the import entry point from the keyboard and respects its busy guard", () => {
  vi.stubGlobal("__APP_VERSION__", "0.2.0");
  const onImport = vi.fn(async () => {});
  render(<MenuBar onImport={onImport} />);
  const nativeModifier = /mac/i.test(navigator.platform) ? { metaKey: true } : { ctrlKey: true };
  fireEvent.keyDown(window, { key: "o", ...nativeModifier });
  expect(onImport).toHaveBeenCalledOnce();
  act(() => useAppStore.setState({ importBusy: true }));
  fireEvent.keyDown(window, { key: "o", ...nativeModifier });
  expect(onImport).toHaveBeenCalledOnce();
});

it.each([{ ctrlKey: true }, { metaKey: true }])("separates Smart brush S from document save %o", async modifier => {
  vi.stubEnv("VITE_FEEDBACK_URL", "");
  useAppStore.setState({
    language: "en", activeTool: PaintTool.View, activeTabId: 42, projectPath: "/tmp/test.3mf",
    meshData: {
      tabId: 42, vertices: [], faces: [], faceColors: [], segmentLabels: [], segments: [],
      faceCount: 0, bbox: { min: [0, 0, 0], max: [1, 1, 1] },
    },
  });
  vi.mocked(invoke).mockResolvedValue("Exported to /tmp/test.3mf");
  render(<><MenuBar onImport={vi.fn()} /><Toolbar onProjection={vi.fn()} /></>);
  fireEvent.keyDown(window, { key: "s" });
  expect(screen.getByRole("button", { name: "Smart" }).getAttribute("aria-pressed")).toBe("true");
  expect(invoke).not.toHaveBeenCalled();
  fireEvent.keyDown(window, { key: "v" });
  await act(async () => { fireEvent.keyDown(window, { key: "s", ...modifier }); });
  await vi.waitFor(() => expect(invoke).toHaveBeenCalledWith("export_3mf_command", expect.objectContaining({ tabId: 42, preserveSource: true })));
  expect(useAppStore.getState().activeTool).toBe(PaintTool.View);
});
