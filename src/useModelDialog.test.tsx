import { StrictMode } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useAppStore } from "./store/appStore";
import type { MeshData } from "./types/mesh";
import { modelDialogs, useModelDialog } from "./useModelDialog";

vi.mock("./components/Viewport/Viewport", () => ({
  projectionViewAxes: () => ({ right: [1, 0, 0], up: [0, 1, 0] }),
}));

const mesh = { faceCount: 16 } as MeshData;
const kinds = ["reference", "projection", "band"] as const;
const Tool = ({ onClose, tab }: { onClose: () => void; tab: number }) =>
  <button onClick={onClose}>Close tool {tab}</button>;

function Workspace() {
  const { projection, openModelDialog, closeProjection, projectionApplying } = useModelDialog();
  const toast = useAppStore(s => s.toast);
  return <>
    <div>Unsaved model</div>
    {toast && <div role="status">{toast}</div>}
    {kinds.map(kind => <button key={kind} onClick={() => void openModelDialog(kind)}>{kind}</button>)}
    <button onClick={closeProjection}>Close workspace tool</button>
    {projection && <projection.Dialog tab={projection.tab} mesh={projection.mesh} axes={projection.axes}
      onClose={closeProjection} applying={projectionApplying} />}
  </>;
}

beforeEach(() => {
  useAppStore.setState({ activeTabId: 3, meshData: mesh, importBusy: false, paintDirty: true,
    language: "en", toast: null });
});
afterEach(() => { vi.restoreAllMocks(); });

it.each(kinds)("resolves the actual %s module to its dialog", async kind => {
  expect(typeof await modelDialogs[kind]()).toBe("function");
});

it.each(kinds)("preserves the workspace and retries a failed %s import", async kind => {
  const load = vi.spyOn(modelDialogs, kind)
    .mockRejectedValueOnce(new Error("chunk unavailable"))
    .mockResolvedValueOnce(Tool);
  render(<StrictMode><Workspace /></StrictMode>);
  expect(load).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText(kind));
  expect((await screen.findByRole("status")).textContent).toMatch(/open it again/i);
  expect(screen.getByText("Unsaved model")).toBeTruthy();
  expect(useAppStore.getState()).toMatchObject({ importBusy: false, paintDirty: true, activeTabId: 3 });
  expect(useAppStore.getState().meshData).toBe(mesh);
  fireEvent.click(screen.getByText(kind));
  const close = await screen.findByText("Close tool 3");
  expect(load).toHaveBeenCalledTimes(2);
  expect(useAppStore.getState().importBusy).toBe(true);
  fireEvent.click(close);
  expect(useAppStore.getState().importBusy).toBe(false);
  expect(screen.queryByText("Close tool 3")).toBeNull();
});

it("ignores a late failure when another dialog already owns the workspace", async () => {
  let fail!: (e: Error) => void;
  vi.spyOn(modelDialogs, "reference").mockReturnValue(new Promise((_, reject) => { fail = reject; }));
  vi.spyOn(modelDialogs, "band").mockResolvedValue(Tool);
  render(<Workspace />);
  fireEvent.click(screen.getByText("reference"));
  fireEvent.click(screen.getByText("Close workspace tool"));
  fireEvent.click(screen.getByText("band"));
  await screen.findByText("Close tool 3");
  await act(async () => fail(new Error("old request")));
  expect(screen.queryByRole("status")).toBeNull();
  expect(screen.getByText("Close tool 3")).toBeTruthy();
  expect(useAppStore.getState().importBusy).toBe(true);
});

it.each(["switch", "unmount"])("drops late success after %s", async action => {
  let finish!: (tool: typeof Tool) => void;
  vi.spyOn(modelDialogs, "reference").mockReturnValue(new Promise(resolve => { finish = resolve; }));
  const { unmount } = render(<Workspace />);
  fireEvent.click(screen.getByText("reference"));
  expect(useAppStore.getState().importBusy).toBe(true);
  if (action === "switch") useAppStore.setState({ activeTabId: 4 });
  else unmount();
  await act(async () => finish(Tool));
  await waitFor(() => expect(useAppStore.getState().importBusy).toBe(false));
  expect(screen.queryByText("Close tool 3")).toBeNull();
});
