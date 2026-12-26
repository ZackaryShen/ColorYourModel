import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "./App";
import { useAppStore } from "./store/appStore";
import { PaintTool, type MeshData } from "./types/mesh";

vi.mock("@react-three/fiber", async importOriginal => ({...await importOriginal<object>(), Canvas: () => null}));
vi.mock("@tauri-apps/api/event", () => ({ listen: async () => () => {} }));
vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => ({ onCloseRequested: async () => () => {} }) }));
vi.mock("./hooks/useDropImport", () => ({useDropImport: () => ({dragOver:false})}));
vi.mock("./hooks/useAutoUpdateCheck", () => ({useAutoUpdateCheck: () => {}}));

afterEach(() => {
  cleanup();
  useAppStore.setState(useAppStore.getInitialState());
  vi.unstubAllGlobals();
});

it("removes the seed editor on close, Escape and tool changes without leaving dead overlays", () => {
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  vi.stubGlobal("__APP_VERSION__", "test");
  useAppStore.setState({language:"zh", guideEnabled:false, isLoaded:true, activeTool:PaintTool.View,
    meshData:{ faceCount:0, vertices:[], faces:[], segmentLabels:[], faceColors:[], segments:[] } as unknown as MeshData});
  const {container} = render(<App/>);
  const state = useAppStore.getState();
  act(() => state.addSeedPoint({ x:0, y:0, z:0, faceIndex:0 }));
  for (const exit of ["close", "escape", "switch", "slider", "close"]) {
    act(() => state.setActiveTool(PaintTool.Seed));
    expect(container.querySelectorAll(".seed-editor")).toHaveLength(1);
    expect(container.querySelector(".workspace-inspector .seed-editor")).toBeTruthy();
    expect(container.querySelector(".seed-editor")?.textContent).not.toContain("点击播种");
    if (exit === "close") fireEvent.click(screen.getByRole("button", {name:/关闭种子面板/}));
    if (exit === "slider") fireEvent.keyDown(container.querySelector(".seed-editor input[type=range]")!,{key:"Escape"});
    if (exit === "escape") fireEvent.keyDown(window,{key:"Escape"});
    if (exit === "switch") act(() => state.setActiveTool(PaintTool.Fill));
    expect(useAppStore.getState().activeTool).toBe(exit==="switch" ? PaintTool.Fill : PaintTool.View);
    expect(container.querySelectorAll(".seed-editor")).toHaveLength(0);
    expect(container.querySelectorAll(".viewport-display")).toHaveLength(1);
    expect(useAppStore.getState().seedPoints).toHaveLength(1);
  }
});
