import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { useAppStore } from "../../store/appStore";
import type { MachineSummary } from "../../types/export";
import { ExportDialog } from "./ExportDialog";

const { invoke, save } = vi.hoisted(() => ({ invoke: vi.fn(), save: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke }));
vi.mock("@tauri-apps/api/event", () => ({ listen: async () => () => {} }));
vi.mock("@tauri-apps/plugin-dialog", () => ({ save }));

const u1: MachineSummary = {
  id: "snapmaker_u1", vendor: "Snapmaker", name: "U1", nozzles: ["0.4"],
  targetSlicers: ["orcaslicer", "snapmaker_orca"],
  processes: [{ name: "U1 Standard", nozzles: ["0.4"], layerHeight: "0.2" }],
  filaments: [{ name: "U1 PLA", nozzles: ["0.4"], material: "PLA", vendor: "Snapmaker" }],
};
const s1 = {
  id: "anycubic_kobra_s1", vendor: "Anycubic", name: "Kobra S1", nozzles: ["0.4", "0.6"],
  targetSlicers: ["anycubic_slicer_next"],
  maxColorSlots: 4,
  processes: [
    { name: "S1 Standard", nozzles: ["0.4"], layerHeight: "0.2" },
    { name: "S1 HQ", nozzles: ["0.4"], layerHeight: "0.2" },
    { name: "S1 0.6 Standard", nozzles: ["0.6"], layerHeight: "0.3" },
  ],
  filaments: [
    { name: "S1 PLA", nozzles: ["0.4"], material: "PLA", vendor: "Anycubic" },
    { name: "S1 PLA Matte", nozzles: ["0.4"], material: "PLA", vendor: "Anycubic" },
    { name: "S1 0.6 PLA", nozzles: ["0.6"], material: "PLA", vendor: "Anycubic" },
  ],
};
const kobraX = {
  ...s1,
  id: "anycubic_kobra_x",
  name: "Kobra X",
  maxColorSlots: 19,
};

let palette: string[];

beforeEach(() => {
  palette = ["#FF0000", "#0000FF"];
  invoke.mockReset().mockImplementation(async (command: string) => {
    if (command === "list_export_presets") return [u1, s1, kobraX];
    if (command === "export_palette_preview") return palette;
    if (command === "export_3mf_command") return "Exported to sample.3mf";
    throw new Error(command);
  });
  save.mockReset().mockResolvedValue("sample.3mf");
  useAppStore.setState({
    language: "en",
    lastExportSelection: null,
    meshData: {
      vertices: [], faces: [], faceColors: [], segmentLabels: [], segments: [],
      bbox: { min: [0, 0, 0], max: [1, 1, 1] }, faceCount: 2,
    },
  });
});

it("switches from U1 to Kobra S1 and exports valid Anycubic presets for the new nozzle", async () => {
  const user = userEvent.setup();
  render(<ExportDialog onClose={() => {}} />);
  const machine = (await screen.findByRole("option", { name: "Anycubic — Kobra S1" })).closest("select")!;
  await user.selectOptions(machine, s1.id);
  expect(screen.getByRole("option", { name: "Anycubic Slicer Next" })).toBeTruthy();
  expect(screen.queryByRole("option", { name: "Snapmaker Orca" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "0.6mm" }));
  await user.click(screen.getByRole("button", { name: "Choose location & export" }));

  await waitFor(() => expect(invoke).toHaveBeenCalledWith("export_3mf_command", {
    path: "sample.3mf",
    selection: {
      machineId: s1.id, nozzleDiameter: "0.6", processName: "S1 0.6 Standard",
      filamentNames: ["S1 0.6 PLA", "S1 0.6 PLA"], targetSlicer: "anycubic_slicer_next",
    },
  }));
});

it("restores a saved Anycubic selection without overwriting its chosen process or materials", async () => {
  useAppStore.getState().setLastExportSelection({
    machineId: s1.id, nozzleDiameter: "0.4", processName: "S1 HQ",
    filamentNames: ["S1 PLA Matte", "S1 PLA"], targetSlicer: "anycubic_slicer_next",
  });
  const user = userEvent.setup();
  render(<ExportDialog onClose={() => {}} />);
  await screen.findByRole("option", { name: "S1 HQ (0.2mm)" });
  await user.click(screen.getByRole("button", { name: "Choose location & export" }));
  await waitFor(() => expect(invoke).toHaveBeenCalledWith("export_3mf_command", {
    path: "sample.3mf",
    selection: {
      machineId: s1.id, nozzleDiameter: "0.4", processName: "S1 HQ",
      filamentNames: ["S1 PLA Matte", "S1 PLA"], targetSlicer: "anycubic_slicer_next",
    },
  }));
});

it("blocks a fifth ACE colour without opening the save dialog", async () => {
  palette = ["#FF0000", "#0000FF", "#00FF00", "#FF00FF", "#808080"];
  const user = userEvent.setup();
  render(<ExportDialog onClose={() => {}} />);
  const machine = (await screen.findByRole("option", { name: "Anycubic — Kobra S1" })).closest("select")!;
  await user.selectOptions(machine, s1.id);
  expect((await screen.findByRole("alert")).textContent).toMatch(/5 filament slots.*up to 4/);
  const confirm = screen.getByRole<HTMLButtonElement>("button", { name: "Choose location & export" });
  expect(confirm.disabled).toBe(true);
  await user.click(confirm);
  expect(save).not.toHaveBeenCalled();
});

it("requests an Anycubic palette and exports all nineteen Kobra X slots", async () => {
  palette = Array.from({ length: 19 }, (_, index) => `#${index.toString(16).padStart(6, "0")}`);
  const user = userEvent.setup();
  render(<ExportDialog onClose={() => {}} />);
  const machine = (await screen.findByRole("option", { name: "Anycubic — Kobra X" })).closest("select")!;
  await user.selectOptions(machine, kobraX.id);
  await screen.findByRole("checkbox", { name: "Select slot 19" });
  expect(invoke).toHaveBeenCalledWith("export_palette_preview", { targetSlicer: "anycubic_slicer_next" });
  await user.click(screen.getByRole("button", { name: "Choose location & export" }));
  await waitFor(() => expect(invoke).toHaveBeenCalledWith("export_3mf_command", {
    path: "sample.3mf",
    selection: {
      machineId: kobraX.id, nozzleDiameter: "0.4", processName: "S1 Standard",
      filamentNames: Array(19).fill("S1 PLA"), targetSlicer: "anycubic_slicer_next",
    },
  }));
});
