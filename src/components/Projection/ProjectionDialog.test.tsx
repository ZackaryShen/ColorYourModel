import { forwardRef, useEffect, useImperativeHandle } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import { useAppStore } from "../../store/appStore";
import type { MeshData } from "../../types/mesh";
import { ProjectionDialog } from "./ProjectionDialog";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
let autoPlace = false;
const placeAt = vi.hoisted(() => vi.fn<(x: number, y: number) => boolean>());
vi.mock("./ProjectionCanvas", () => ({
  ProjectionCanvas: forwardRef(function TestCanvas(
    {
      result,
      showBaked,
      onDraw,
      onTransform,
    }: {
      result: MeshData | null;
      showBaked: boolean;
      onDraw: (mesh: MeshData) => void;
      onTransform: (patch: object, place: boolean) => void;
    },
    ref,
  ) {
    useImperativeHandle(ref, () => ({ placeAt }));
    useEffect(() => {
      if (result && showBaked) onDraw(result);
    }, [result, showBaked, onDraw]);
    useEffect(() => {
      if (autoPlace) onTransform({}, true);
    }, []);
    return <button onClick={() => onTransform({}, true)}>Place test</button>;
  }),
}));
const mesh: MeshData = {
  tabId: 7,
  vertices: [0, 0, 0, 1, 0, 0, 0, 1, 0],
  faces: [0, 1, 2],
  faceCount: 1,
  faceColors: [120, 40, 30, 255],
  bbox: { min: [0, 0, 0], max: [1, 1, 0] },
  segments: [],
  segmentLabels: [0],
};
const result = { ...mesh, details: { covered: 1, palette: [[120, 40, 30]] } };
const button = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name });
let respond: ((p: typeof result) => void)[];
let onClose: () => void;

beforeEach(() => {
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: {
      configurable: true,
      value(this: HTMLDialogElement) {
        this.open = true;
      },
    },
    close: {
      configurable: true,
      value(this: HTMLDialogElement) {
        this.open = false;
      },
    },
  });
  useAppStore.setState({ language: "en", activeTabId: 7, meshData: mesh });
  autoPlace = false;
  placeAt.mockReset();
  respond = [];
  vi.mocked(invoke)
    .mockReset()
    .mockImplementation(async (cmd) => {
      if (cmd === "begin_projection") return { ...mesh, details: { revision: 53, hiddenLabels: [] } };
      if (cmd === "load_projection_source")
        return Uint8Array.from([2, 0, 0, 0, 1, 0, 0, 0, 255, 0, 0, 255, 0, 0, 255, 255]).buffer;
      if (cmd === "prepare_projection") return new Promise((resolve) => respond.push(resolve));
      if (cmd === "apply_projection") return mesh;
    });
  onClose = vi.fn();
});

function start(whole = true) {
  const rendered = render(
    <ProjectionDialog
      tab={7}
      mesh={mesh}
      axes={{ right: [1, 0, 0], up: [0, 1, 0] }}
      applying={{ current: false }}
      onClose={onClose}
    />,
  );
  if (whole) fireEvent.click(button("Tile whole model"));
  return rendered;
}

it("discards a delayed bake when the material changes, then applies only the displayed candidate once", async () => {
  start();
  await waitFor(() => expect(respond).toHaveLength(1));
  fireEvent.click(button("Walnut"));
  await waitFor(() => expect(respond).toHaveLength(2));
  await act(async () => respond[0](result));
  expect(button("Apply to plate").disabled).toBe(true);
  await act(async () => respond[1](result));
  expect(button("Apply to plate").disabled).toBe(false);
  fireEvent.click(button("Original image"));
  expect(button("Apply to plate").disabled).toBe(true);
  fireEvent.click(button("Baked colors"));
  const apply = button("Apply to plate");
  fireEvent.click(apply);
  fireEvent.click(apply);
  await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  const calls = vi.mocked(invoke).mock.calls;
  const prepares = calls.filter(([cmd]) => cmd === "prepare_projection");
  const jobId = (prepares[1][1] as { jobId: number }).jobId;
  expect(calls.filter(([cmd]) => cmd === "apply_projection")).toEqual([["apply_projection", { jobId }]]);
});

it("temporarily compares the original with the bake without rebaking or applying the wrong view", async () => {
  start();
  await waitFor(() => expect(respond).toHaveLength(1));
  await act(async () => respond[0](result));
  const dialog = screen.getByRole("dialog");
  fireEvent.keyDown(dialog, { key: "c", metaKey: true });
  expect(button("Baked colors").getAttribute("aria-pressed")).toBe("true");
  fireEvent.keyDown(dialog, { key: "c" });
  expect(button("Original image").getAttribute("aria-pressed")).toBe("true");
  expect(button("Apply to plate").disabled).toBe(true);
  fireEvent.keyUp(dialog, { key: "c" });
  expect(button("Baked colors").getAttribute("aria-pressed")).toBe("true");
  expect(button("Apply to plate").disabled).toBe(false);
  fireEvent.click(button("Original image"));
  fireEvent.keyDown(dialog, { key: "c" });
  expect(button("Baked colors").getAttribute("aria-pressed")).toBe("true");
  expect(button("Apply to plate").disabled).toBe(true);
  fireEvent.blur(window);
  expect(button("Original image").getAttribute("aria-pressed")).toBe("true");
  expect(respond).toHaveLength(1);
});

it("shows that the original is still displayed until baking finishes", async () => {
  start();
  await waitFor(() => expect(respond).toHaveLength(1));
  expect(screen.getByRole("status", { name: "Baking…" }).textContent).toContain("Original image");
  expect(button("Hold to compare").disabled).toBe(true);
  await act(async () => respond[0](result));
  expect(button("Hold to compare").disabled).toBe(false);
});

it("releases the source and cancels an in-flight bake on dismissal", async () => {
  const rendered = start();
  await waitFor(() => expect(respond).toHaveLength(1));
  fireEvent.click(button("Cancel"));
  expect(onClose).toHaveBeenCalledOnce();
  rendered.unmount();
  const calls = vi.mocked(invoke).mock.calls;
  const request = calls.find(([cmd]) => cmd === "prepare_projection")![1] as {
    jobId: number;
    sourceId: number;
  };
  expect(calls).toContainEqual(["cancel_projection", { jobId: request.jobId }]);
  expect(calls).toContainEqual(["release_projection_source", { sourceId: request.sourceId }]);
  await act(async () => respond[0](result));
  expect(calls.filter(([cmd]) => cmd === "apply_projection")).toHaveLength(0);
});

it("selects the dragged material at its release point only when the drop hits the model", async () => {
  start(false);
  const walnut = button("Walnut");
  const drop = () =>
    fireEvent(walnut, new MouseEvent("pointerup", { button: 0, clientX: 372, clientY: 218, bubbles: true }));
  await waitFor(() =>
    expect(invoke).toHaveBeenCalledWith(
      "load_projection_source",
      expect.objectContaining({ source: { preset: "oak" } }),
    ),
  );
  placeAt.mockReturnValue(false);
  drop();
  fireEvent.click(walnut, { detail: 1 });
  expect(walnut.getAttribute("aria-pressed")).toBe("false");
  placeAt.mockReturnValue(true);
  drop();
  expect(placeAt).toHaveBeenCalledWith(372, 218);
  expect(walnut.getAttribute("aria-pressed")).toBe("true");
  await waitFor(() =>
    expect(invoke).toHaveBeenCalledWith(
      "load_projection_source",
      expect.objectContaining({ source: { preset: "walnut" } }),
    ),
  );
});

it("keeps the dialog open and binds the next placement to the applied plate", async () => {
  let revision = 53;
  let backendMesh = mesh;
  const baseInvoke = vi.mocked(invoke).getMockImplementation()!;
  vi.mocked(invoke).mockImplementation(async (cmd, args) => {
    if (cmd === "begin_projection") return { ...backendMesh, details: { revision, hiddenLabels: [] } };
    if (cmd === "apply_projection") {
      revision++;
      backendMesh = { ...mesh, hasProjectionPaint: true, faceColors: [120, 19, 1, 255] };
      return backendMesh;
    }
    return baseInvoke(cmd, args);
  });
  autoPlace = true;
  start(false);
  await waitFor(() => expect(respond).toHaveLength(1));
  await act(async () => respond[0](result));
  fireEvent.click(button("Apply and continue"));
  await waitFor(() =>
    expect(screen.getByText("Placement applied. Choose where to place the next image.")).toBeTruthy(),
  );
  expect(onClose).not.toHaveBeenCalled();
  expect(useAppStore.getState().meshData?.faceColors).toEqual([120, 19, 1, 255]);
  expect(button("Apply to plate").disabled).toBe(true);
  expect(respond).toHaveLength(1);
  fireEvent.click(button("Place test"));
  await waitFor(() => expect(respond).toHaveLength(2));
  expect(
    vi
      .mocked(invoke)
      .mock.calls.filter(([cmd]) => cmd === "prepare_projection")
      .at(-1)?.[1],
  ).toMatchObject({ revision: 54 });
});

it("rebakes the decal at the width chosen with the scale slider", async () => {
  autoPlace = true;
  start(false);
  await waitFor(() => expect(respond).toHaveLength(1));
  await act(async () => respond[0](result));
  fireEvent.click(button("Scale"));
  const scale = screen.getByRole("slider", { name: "Scale pattern width" });
  fireEvent.change(scale, { target: { value: "1000" } });
  expect(scale.getAttribute("aria-valuetext")).toBe("2 mm");
  expect(button("Apply to plate").disabled).toBe(true);
  await waitFor(() => expect(respond).toHaveLength(2));
  expect(
    vi
      .mocked(invoke)
      .mock.calls.filter(([cmd]) => cmd === "prepare_projection")
      .at(-1)?.[1],
  ).toMatchObject({ params: { widthMm: 2 } });
});
