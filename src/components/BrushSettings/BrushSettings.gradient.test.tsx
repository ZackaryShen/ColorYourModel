import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it } from "vitest";
import { useAppStore } from "../../store/appStore";
import { PaintTool, type MeshData } from "../../types/mesh";
import { BrushSettings } from "./BrushSettings";

const mesh: MeshData = {
  vertices: [], faces: [], faceColors: [], segmentLabels: [], segments: [],
  faceCount: 0, bbox: { min: [0, 0, 0], max: [1, 1, 1] },
};

beforeEach(() => {
  useAppStore.setState({
    activeTool: PaintTool.Brush, language: "en", meshData: mesh, gradientEnabled: false,
    gradientStops: [[255, 0, 0, 255], [0, 0, 255, 255]],
    gradientContext: null, hasGradientPaint: false, showSavedGradientGuide: false,
  });
});

it("edits and reorders one stop list shared by Brush and Fill", () => {
  render(<BrushSettings />);
  fireEvent.click(screen.getByRole("checkbox", { name: "Gradient" }));
  expect(screen.getByRole("button", { name: "Remove colour stop 1" })).toHaveProperty("disabled", true);
  fireEvent.click(screen.getByRole("button", { name: "Add colour stop" }));
  fireEvent.change(screen.getByLabelText("Colour stop 3"), { target: { value: "#ff9900" } });
  fireEvent.click(screen.getByRole("button", { name: "Move colour stop 3 up" }));
  act(() => useAppStore.getState().setActiveTool(PaintTool.Fill));

  const stops = screen.getByRole("group", { name: "Colour stops" });
  expect(within(stops).getByLabelText("Colour stop 1")).toHaveProperty("value", "#ff0000");
  expect(within(stops).getByLabelText("Colour stop 2")).toHaveProperty("value", "#ff9900");
  expect(within(stops).getByLabelText("Colour stop 3")).toHaveProperty("value", "#0000ff");
  fireEvent.click(within(stops).getByRole("button", { name: "Remove colour stop 2" }));
  expect(within(stops).queryByLabelText("Colour stop 3")).toBeNull();
});

it("disables the gradient mode on a texture plate", () => {
  useAppStore.setState({ gradientEnabled: true, meshData: { ...mesh, texturePainting: true } });
  render(<BrushSettings />);
  expect(screen.getByRole("checkbox", { name: "Gradient" })).toHaveProperty("disabled", true);
  expect(screen.queryByRole("group", { name: "Colour stops" })).toBeNull();
});

it("restores the saved fill and ordered palette when the project opens", () => {
  render(<BrushSettings />);
  const project = {
    ...mesh,
    gradientContext: {
      tool: PaintTool.Fill,
      stops: [[235, 65, 75, 255], [0, 176, 240, 255]],
      radius: 2.5,
      points: [{ faceId: 0, point: [0, 0, 0] }, { faceId: 1, point: [2, 0, 0] }],
      wholeRegion: true,
    },
  } as MeshData;
  act(() => useAppStore.getState().setMeshData(project));

  expect(useAppStore.getState().activeTool).toBe(PaintTool.Fill);
  expect(screen.getByRole("checkbox", { name: "Gradient" })).toHaveProperty("checked", true);
  fireEvent.click(screen.getByRole("button", { name: "Colour stops" }));
  expect(screen.getByLabelText("Colour stop 1")).toHaveProperty("value", "#eb414b");
  expect(screen.getByLabelText("Colour stop 2")).toHaveProperty("value", "#00b0f0");
  const showDirection = screen.getByRole("button", { name: "Show saved direction" });
  fireEvent.click(showDirection);
  expect(showDirection.getAttribute("aria-pressed")).toBe("true");

  act(() => useAppStore.getState().setMeshData(mesh));
  expect(screen.getByRole("checkbox", { name: "Gradient" })).toHaveProperty("checked", false);
  expect(screen.queryByRole("button", { name: "Show saved direction" })).toBeNull();
});

it("identifies restored legacy paint without opening a guessed tool or direction", () => {
  useAppStore.setState({ activeTool: PaintTool.View });
  render(<BrushSettings />);
  act(() => useAppStore.getState().setMeshData({ ...mesh, hasGradientPaint: true }));

  expect(screen.getByRole("status").textContent).toContain("Gradient colours restored");
  expect(useAppStore.getState().activeTool).toBe(PaintTool.View);
  expect(screen.queryByRole("button", { name: "Show saved direction" })).toBeNull();
});

it("shows the radius directly and limits expanded parameters to those consumed by the tool", () => {
  render(<BrushSettings />);
  const radius = screen.getByRole("slider", { name: "Radius" });
  fireEvent.change(radius, { target: { value: "19.5" } });
  expect(useAppStore.getState().brushRadius).toBe(19.5);
  fireEvent.click(screen.getByRole("button", { name: "Parameters" }));
  fireEvent.change(screen.getByRole("slider", { name: "Strength" }), { target: { value: "0.45" } });
  fireEvent.change(screen.getByRole("combobox", { name: "Falloff" }), { target: { value: "linear" } });
  expect(useAppStore.getState()).toMatchObject({ brushStrength: 0.45, brushFalloff: "linear" });
  act(() => useAppStore.getState().setActiveTool(PaintTool.Spray));
  fireEvent.click(screen.getByRole("button", { name: "Parameters" }));
  expect(screen.queryByRole("combobox", { name: "Falloff" })).toBeNull();
  act(() => useAppStore.getState().setActiveTool(PaintTool.Eyedropper));
  expect(screen.queryByRole("slider")).toBeNull();
  expect(screen.queryByRole("button", { name: "Flat" })).toBeNull();
});

it("guides a click to fill a partition and keeps the local radius available for unassigned faces", () => {
  const segments = [{ id: 12, name: "Region 1", color: null, faceCount: 2 }];
  useAppStore.setState({ activeTool: PaintTool.Fill, meshData: { ...mesh, faceCount: 2, segments } });
  render(<BrushSettings />);
  expect(screen.getByText("Click a region to fill it")).toBeTruthy();
  expect(screen.queryByRole("slider")).toBeNull();
  act(() => useAppStore.setState({ meshData: { ...mesh, faceCount: 3, segments } }));
  expect(screen.getByRole("slider")).toBeTruthy();
});

it("clears the obsolete path after undoing the first stroke but keeps the brush ready", () => {
  const s = useAppStore.getState();
  s.setGradientEnabled(true);
  s.setBrushRadius(9.5);
  const ramp = useAppStore.getState().gradientStops;
  s.rememberGradientContext({
    tool:PaintTool.Brush, points:[{faceId:1,point:[0,0,0]}], stops:ramp, radius:9.5, wholeRegion:false,
  });
  s.setSavedGradientGuide(true);
  s.restoreHistoryGradient(null, false);
  expect(useAppStore.getState()).toMatchObject({
    gradientContext:null, hasGradientPaint:false, showSavedGradientGuide:false,
    activeTool:PaintTool.Brush, gradientEnabled:true, brushRadius:9.5, gradientStops:ramp,
  });
});
