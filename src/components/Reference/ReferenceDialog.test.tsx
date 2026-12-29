import React from "react";
import { act, render, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ReferenceDialog } from "./ReferenceDialog";
import { useAppStore } from "../../store/appStore";
import { createCustomProvider, editProvider, rememberProvider } from "./visionProviders";
import type { MeshData } from "../../types/mesh";

const stubs = vi.hoisted(() => ({
  realSettings: false,
  invoke: vi.fn(),
  analyze: vi.fn(),
  local: vi.fn(),
  binding: vi.fn(),
  assembly: vi.fn(),
  parity: vi.fn(),
  relief: vi.fn(),
  manualWall: vi.fn(),
}));
vi.mock("@tauri-apps/api/core", () => ({ invoke: stubs.invoke }));
vi.mock("./semanticRelief", () => ({
  suggestSemanticReliefs: stubs.relief,
  prepareManualCavityLeftWall: stubs.manualWall,
}));
vi.mock("./referenceBinding", () => ({
  captureReference: stubs.binding,
  captureAssemblyReference: stubs.assembly,
  readAssemblyPhotoParity: stubs.parity,
}));
vi.mock("./vision", async (importOriginal) => ({
  ...await importOriginal<typeof import("./vision")>(),
  analyzeVision: stubs.analyze,
  extractLocalPatches: stubs.local,
  loadVisionConfig: () => ({ endpoint: "", model: "", apiKey: "" }),
  wasVisionVerified: () => false,
  rememberVisionConfig: () => {},
}));
vi.mock("./VisionSettings", async (original) => {
  const { VisionSettings: Settings } = await original<typeof import("./VisionSettings")>();
  return {
    VisionSettings: (props: React.ComponentProps<typeof Settings>) => {
      if (stubs.realSettings) return <Settings {...props} />;
      const { onChange, onSave, onProvider } = props;
      return <>
        <button onClick={() => onChange({endpoint: "https://example.test/v1", model: "vision", apiKey: ""})}>test provider</button>
        <button onClick={() => onProvider?.("openai")}>switch provider</button>
        {onSave && <button onClick={() => void onSave()}>save profile</button>}
      </>;
    },
  };
});
vi.mock("./whiteAtlas", () => ({
  whiteAtlas: (images: string[], groups: { id: string }[], _count: number, numbers = new Map()) => {
    // Only the visible region receives a badge in the real atlas.
    numbers.set(groups[0].id,1);
    return {images, visible:[[1]], numbers};
  },
}));
vi.mock("./ReferenceViewport", async () => {
  const R = await import("react");
  return {
    ReferenceViewport: R.forwardRef((p: any, ref: any) => {
      R.useImperativeHandle(ref, () => ({
        meshViews: (review: boolean) => [review ? "rear" : "front"],
        capture: () => ({
          image: "data:image/png;base64,xx",
          figureGuide: () => ({ points: [{x:50,y:30,face:0},{x:100,y:80,face:2},{x:160,y:90,face:1}],
            span: 160, towardCamera: [0,0,1] }),
          pickFace: () => 1,
          project: (p: number[]) => p.slice(0, 2),
          select: (poly: number[][]) => (poly[0][0] > 0.5 ? [2] : [0]),
          semantic: {
            image: "data:image/png;base64,numbered",
            parts: new Map([[1, [0, 1]], [2, [2]]]),
            reliefModel: async () => ({}),
            selectContour: async () => [0],
          },
        }),
      }));
      return (
        <div>
          Visible faces {p.regions.flatMap((r: any) => r.faceIndices).join(",")}
          {p.onLockedPick && <>
            <button onClick={() => p.onLockedPick([.7, .4])}>Test pick adjacent surface</button>
            <button onClick={() => p.onLockedPick([.4, .5])}>Test pick wall</button>
          </>}
        </div>
      );
    }),
  };
});
const mesh: MeshData = {
  tabId: 5,
  faceCount: 3,
  bbox: { min: [0, 0, 0], max: [1, 1, 1] },
  vertices: [],
  faces: [],
  faceColors: [],
  segmentLabels: [],
  segments: [],
};
const axes = { right: [1, 0, 0], up: [0, 0, 1] } as const;
const response = {
  message: "Two patches",
  patches: [0.7, 0.3].map((x, i) => ({
    side: i ? "right" : "left",
    contour: [
      [x - 0.05, 0.45],
      [x + 0.05, 0.45],
      [x, 0.55],
    ],
    referenceAnchor: [x, 0.5],
    targetAnchor: [x, 0.5],
    reason: "",
  })),
};
function start(mode: "panda" | "semantic" = "panda") {
  const close = vi.fn();
  const { container } = render(
    <ReferenceDialog tab={5} mesh={mesh} axes={axes as any} onClose={close} />,
  );
  const modeSelect = screen.queryByLabelText("Segmentation mode");
  if (modeSelect) fireEvent.change(modeSelect, { target: { value: mode } });
  fireEvent.change(container.querySelector("input[type=file]")!, {
    target: { files: [new File(["a"], "panda.png", { type: "image/png" })] },
  });
  return close;
}
beforeEach(() => {
  stubs.realSettings = false;
  vi.clearAllMocks();
  localStorage.clear();
  editProvider("custom", { endpoint: "", model: "", apiKey: "" });
  useAppStore.setState({ activeTabId: 5, language: "en", meshData: mesh });
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  URL.createObjectURL = () => "blob:preview";
  URL.revokeObjectURL = () => {};
  HTMLImageElement.prototype.decode = () => Promise.resolve();
  Object.defineProperties(HTMLImageElement.prototype, {
    naturalWidth: { configurable: true, get: () => 100 },
    naturalHeight: { configurable: true, get: () => 100 },
  });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
    fillRect() {},
    drawImage() {},
    getImageData() {
      return { width: 100, height: 100, data: new Uint8ClampedArray(100 * 100 * 4).fill(255) };
    },
  } as any);
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue(
    "data:image/png;base64,abc",
  );
  stubs.invoke.mockImplementation(async (cmd) => {
    if (cmd === "begin_reference") return 11;
    if (cmd === "detect_eye_regions_auto") return [];
    if (cmd === "apply_reference_regions") return mesh;
    throw Error(cmd);
  });
  stubs.binding.mockResolvedValue({ mesh, revision: 11, hidden: [] });
  stubs.local.mockReturnValue(response);
  stubs.manualWall.mockReset();
});
afterEach(() => vi.unstubAllGlobals());

async function previewMotorcycle(primaryView: "side" | "oblique" | "back", extraPhotos: string[],
    parity: ("direct" | "reflected" | "unknown")[], tireSlot: number | null) {
  const paintPhoto = vi.fn();
  vi.mocked(HTMLCanvasElement.prototype.getContext).mockImplementation(() => ({
    drawImage() {},
    fillRect() {},
    putImageData: paintPhoto,
    getImageData: () => ({ width: 1, height: 1, data: new Uint8ClampedArray(4) }),
  }) as any);
  stubs.binding.mockResolvedValue({ mesh, revision: 11, hidden: [], authoredAssembly: [
    { firstFace: 0, endFace: 2, toObjectSpace: [] },
    { firstFace: 2, endFace: 3, toObjectSpace: [] },
  ] });
  stubs.assembly.mockResolvedValue(mesh);
  stubs.parity.mockResolvedValue(parity);
  const runTires = vi.fn();
  vi.stubGlobal("Worker", class {
    onmessage?: (event: unknown) => void;
    postMessage(job: unknown) {
      runTires(job);
      const band = tireSlot === null ? null : {
        slot: tireSlot, faces: [0], rgb: [20, 20, 20], point: [.5, .6], inner: .7, spacing: 4,
      };
      this.onmessage?.({ data: { band: { tire: band, prior: null } } });
    }
    terminate() {}
  });
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation((cmd, params) => {
    if (cmd === "analyze_semantic_reference") return Promise.resolve({
      subject: "Motorcycle", category: "vehicle", message: "",
      regions: [{ name: "Front wheel", kind: "part", color: "#303030", evidence: { image: 1, point: [.5, .6] },
        partIds: [1], contour: [], anchor: null }],
    });
    if (cmd === "reference_photo_materials") return Promise.resolve([
      { faceIndices: [2], rgb: [200, 35, 30], point: [.6, .5], light: false },
    ]);
    return original(cmd, params);
  });
  start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.change(screen.getByLabelText("View for panda.png"), { target: { value: primaryView } });
  fireEvent.change(document.querySelector("input[type=file]")!, {
    target: { files: extraPhotos.map(name => new File(["photo"], name, { type: "image/png" })) },
  });
  for (const name of extraPhotos) await screen.findByAltText(name);
  fireEvent.click(await screen.findByRole("button", { name: "Preview source positions" }));
  await screen.findByRole("button", { name: "Back to print layout" });
  fireEvent.click(screen.getByRole("button", { name: "Suggest semantic regions" }));
  await screen.findByText(/AI matched \d+ semantic candidates/);
  return { paintPhoto, runTires };
}

it("uses a confirmed secondary side photo for panel evidence when an oblique photo is primary", async () => {
  const { paintPhoto, runTires } = await previewMotorcycle("oblique", ["side.png"], ["unknown", "direct"], 1);
  const panel = screen.getByRole("checkbox", { name: "Red panel surfaces" });
  expect(within(panel.closest(".reference-candidate") as HTMLElement).getByText(/· side\.png$/)).toBeTruthy();
  expect(screen.getByText(/Panel candidates follow colors in side\.png/)).toBeTruthy();
  expect(paintPhoto.mock.calls[0][0]).toBe(runTires.mock.calls[0][0].images[0].pixels);
});

it("skips a mirrored side photo and keeps the original slot of the usable side photo", async () => {
  const { paintPhoto, runTires } = await previewMotorcycle("back", ["mirror-side.png", "side.png"],
    ["unknown", "reflected", "direct"], 2);
  expect(runTires.mock.calls[0][0].images.map((image: { slot: number }) => image.slot)).toEqual([2]);
  expect(screen.getByText(/Skipped 1 mirrored reference images/)).toBeTruthy();
  const panel = screen.getByRole("checkbox", { name: "Red panel surfaces" });
  expect(within(panel.closest(".reference-candidate") as HTMLElement).getByText(/· side\.png$/)).toBeTruthy();
  expect(screen.getByText(/Panel candidates follow colors in side\.png/)).toBeTruthy();
  expect(paintPhoto.mock.calls[0][0]).toBe(runTires.mock.calls[0][0].images[0].pixels);
});

it("keeps the primary side photo available for panel evidence when tire matching fails", async () => {
  const { paintPhoto } = await previewMotorcycle("side", ["back.png"], ["direct", "unknown"], null);
  expect(screen.getByRole("checkbox", { name: "Red panel surfaces" })).toBeTruthy();
  expect(screen.getByText(/Panel candidates follow colors in panda\.png/)).toBeTruthy();
  expect(paintPhoto).toHaveBeenCalledOnce();
});

it.each([null, 0])("skips panel sampling with a back primary and no usable side result (%s)", async (tireSlot) => {
  const { paintPhoto } = await previewMotorcycle("back", ["side.png"], ["unknown", "direct"], tireSlot);
  expect(screen.queryByRole("checkbox", { name: "Red panel surfaces" })).toBeNull();
  expect(screen.queryByRole("checkbox", { name: "Front and rear tire bands" })).toBeNull();
  expect(paintPhoto).not.toHaveBeenCalled();
});

it("does not run side-photo checks for a back photo and an oblique photo", async () => {
  const { paintPhoto, runTires } = await previewMotorcycle("back", ["oblique.png"], ["unknown", "unknown"], null);
  expect(stubs.parity).not.toHaveBeenCalled();
  expect(runTires).not.toHaveBeenCalled();
  expect(paintPhoto).not.toHaveBeenCalled();
});

it("previews the left inner wall without references, then combines only explicit picks across locked views", async () => {
  stubs.binding.mockResolvedValue({ mesh, revision: 11, hidden: [], authoredAssembly: [{}] });
  stubs.assembly.mockResolvedValue({ ...mesh, faceCount: 7 });
  const lock = (faces: number[]) => ({ proposal: { point: [.4,.5], faceIndices: faces },
    acceptsPick: ([x]: number[], face: number) => x === .4 && face === 1 });
  stubs.manualWall.mockResolvedValueOnce(lock([0, 1])).mockResolvedValueOnce(lock([1, 2]));
  const { container } = render(<ReferenceDialog tab={5} mesh={mesh} axes={axes as any} onClose={() => {}} />);
  fireEvent.click(await screen.findByRole("button", { name: "Show assembly placement" }));
  await screen.findByRole("button", { name: "Back to print layout" });
  fireEvent.change(screen.getByLabelText("Parts to look for"), { target: { value: "Left inner wall" } });
  const apply = screen.getByRole<HTMLButtonElement>("button", { name: "Confirm selected regions" });
  const choose = () => screen.getByRole("checkbox", { name: "Left inner wall (manual)" });
  fireEvent.click(screen.getByRole("button", { name: "Locate left inner wall on model" }));
  await screen.findByRole("button", { name: "Select highlighted left inner wall" });
  expect(apply.disabled).toBe(true);
  expect(screen.queryByRole("checkbox", { name: "Left inner wall (manual)" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Test pick adjacent surface" }));
  expect(apply.disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Test pick wall" }));
  expect(choose()).toBeTruthy();
  expect(apply.disabled).toBe(false);
  expect(screen.getByText("2 faces")).toBeTruthy();
  fireEvent.change(container.querySelector("input[type=file]")!, {
    target: { files: [new File(["a"], "extra.png", { type: "image/png" })] },
  });
  await screen.findByAltText("extra.png");
  expect(choose()).toBeTruthy();
  expect(apply.disabled).toBe(false);

  fireEvent.click(screen.getByRole("button", { name: "Add visible left wall from this view" }));
  await screen.findByRole("button", { name: "Select highlighted left inner wall" });
  expect(apply.disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Select highlighted left inner wall" }));
  expect(screen.getByText("3 faces")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Show evidence" })).toBeNull();
  fireEvent.click(apply);
  await waitFor(() => expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", {
    tabId: 5, revision: 11, regions: [{ name: "Left inner wall (manual)", faceIndices: [0, 1, 2] }],
  }));
  expect(stubs.relief).not.toHaveBeenCalled();
  expect(stubs.parity).not.toHaveBeenCalled();
});
it("keeps cutout opacity for local tracing while sending a white-backed preview", async () => {
  let flattened = false;
  const pixel = new Uint8ClampedArray(4);
  vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue({
    drawImage() {},
    fillRect() { flattened = true; },
    getImageData() {
      pixel[3] = flattened ? 255 : 0;
      return { width: 1, height: 1, data: pixel };
    },
  } as any);
  vi.mocked(HTMLCanvasElement.prototype.toDataURL).mockImplementation(() => {
    expect(flattened).toBe(true);
    return "data:image/jpeg;base64,abc";
  });
  start();
  const button = screen.getByText("Extract dark contours locally") as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  fireEvent.click(button);
  await waitFor(() => expect(stubs.local).toHaveBeenCalled());
  expect(stubs.local.mock.calls[0][0].data[3]).toBe(0);
});

it("applies only selected visible face IDs as one transaction", async () => {
  const close = start();
  const local = screen.getByText("Extract dark contours locally");
  await waitFor(() =>
    expect((local as HTMLButtonElement).disabled).toBe(false),
  );
  fireEvent.click(local);
  await screen.findByText("Two patches");
  fireEvent.click(screen.getByRole("checkbox", { name: "Right eye patch" }));
  fireEvent.click(screen.getByText("Inspect selected faces · orbit"));
  expect(screen.getByText("Visible faces 2")).toBeTruthy();
  fireEvent.click(screen.getByText("Confirm selected regions"));
  await waitFor(() => expect(close).toHaveBeenCalledOnce());
  expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", {
    tabId: 5,
    revision: 11,
    regions: [{ name: "Left eye patch", faceIndices: [2] }],
  });
});
it("drops a late vision result after adding another reference", async () => {
  const close = start();
  await screen.findByAltText("panda.png");
  let resolve!: (v: any) => void;
  stubs.analyze.mockImplementation(
    () =>
      new Promise((r) => {
        resolve = r;
      }),
  );
  fireEvent.click(screen.getByRole("button", { name: /vision providers/i }));
  fireEvent.click(screen.getByText("test provider"));
  fireEvent.click(screen.getByRole("button", { name: /vision providers/i }));
  const ai = screen.getByText("Suggest with vision AI");
  await waitFor(() => expect((ai as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(ai);
  await waitFor(() => expect(stubs.analyze).toHaveBeenCalledOnce());
  const input = document.querySelector("input[type=file]")!;
  fireEvent.change(input, {
    target: { files: [new File(["b"], "other.png", { type: "image/png" })] },
  });
  const { requestId } = stubs.analyze.mock.calls[0][0];
  expect(requestId).toMatch(/^[a-f0-9]{32}$/);
  expect(stubs.invoke).toHaveBeenCalledWith("cancel_reference_vision", {requestId});
  resolve(response);
  await screen.findByAltText("other.png");
  expect(screen.queryByText("Two patches")).toBeNull();
  expect(
    (screen.getByText("Confirm selected regions") as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  expect(close).not.toHaveBeenCalled();
});

it("appends a side view and sends it together with the chosen primary", async () => {
  start();
  await screen.findByAltText("panda.png");
  expect(screen.queryByText("test provider")).toBeNull();
  fireEvent.change(screen.getByLabelText("Add reference images"), {
    target: { files: [new File(["b"], "side.png", { type: "image/png" })] },
  });
  await screen.findByAltText("side.png");
  fireEvent.change(screen.getByLabelText("View for side.png"), { target: { value: "side" } });
  fireEvent.click(screen.getByRole("button", { name: /vision providers/i }));
  fireEvent.click(screen.getByText("test provider"));
  fireEvent.click(screen.getByRole("button", { name: /vision providers/i }));
  stubs.analyze.mockResolvedValue(response);
  const ai = screen.getByText("Suggest with vision AI");
  await waitFor(() => expect((ai as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(ai);
  await screen.findByText("Two patches");
  expect(stubs.analyze.mock.calls[0][1]).toEqual([
    { dataUrl: "data:image/png;base64,abc", view: "unknown" },
    { dataUrl: "data:image/png;base64,abc", view: "side" },
  ]);
});

it("keeps the remaining view usable when the primary image is removed", async () => {
  start();
  await screen.findByAltText("panda.png");
  const files = ["quarter.png", "profile.png"].map((name) =>
    new File(["b"], name, { type: "image/png" }),
  );
  fireEvent.change(screen.getByLabelText("Add reference images"), { target: { files } });
  await screen.findByAltText("profile.png");
  const view = screen.getByAltText("profile.png").closest("li")!;
  fireEvent.click(view.querySelector<HTMLButtonElement>("button[aria-pressed]")!);
  expect(view.querySelector("[aria-pressed=true]")?.textContent).toBe("Primary");
  fireEvent.click(screen.getByRole("button", { name: "Remove profile.png" }));
  expect(screen.queryByAltText("profile.png")).toBeNull();
  expect(screen.getByAltText("panda.png").closest("li")?.querySelector("[aria-pressed=true]")).toBeTruthy();
  expect((screen.getByText("Extract dark contours locally") as HTMLButtonElement).disabled).toBe(false);
});

it("offers settings when AI is unavailable instead of leaving a disabled button", async () => {
  start();
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("button", { name: "Set up vision provider" }));
  expect(screen.getByText("test provider")).toBeTruthy();
  expect(stubs.analyze).not.toHaveBeenCalled();
});

it("prefers a labelled front view over an earlier oblique image", async () => {
  start();
  await screen.findByAltText("panda.png");
  const input = screen.getByLabelText("Add reference images");
  fireEvent.change(input, {
    target: { files: ["熊猫斜侧.png", "熊猫正面.png"].map(
      (name) => new File(["new"], name, { type: "image/png" }),
    ) },
  });
  const front = await screen.findByAltText("熊猫正面.png");
  expect(front.closest("li")?.querySelector("[aria-pressed=true]")).toBeTruthy();
});

it("marks the first eye, advances to the other side, and makes two candidates confirmable", async () => {
  start();
  stubs.local.mockReturnValue({
    ...response,
    patches: response.patches.map((patch) => ({ ...patch, targetAnchor: null })),
  });
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("button", { name: "Extract dark contours locally" }));
  const overlay = await screen.findByRole("img", { name: "Eye patch contour editor" });
  const bounds = vi.spyOn(overlay, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, width: 1000, height: 1000,
  } as DOMRect);
  const pick = (x: number, y: number) => fireEvent(overlay, new MouseEvent("pointerdown", {
    bubbles: true, clientX: x, clientY: y, button: 0,
  }));
  pick(700, 500);
  expect(screen.getByText("Eye centre selected")).toBeTruthy();
  expect(screen.getByRole("status").textContent).toMatch(/Right eye patch/);
  pick(700, 500);
  expect(screen.getByRole("alert").textContent).toMatch(/too close/);
  pick(300, 500);
  expect((screen.getByRole("button", { name: "Confirm selected regions" }) as HTMLButtonElement).disabled).toBe(false);
  bounds.mockRestore();
});

it("shows elapsed time during AI inference and lets local analysis replace a late reply", async () => {
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  let resolveVision!: (value: unknown) => void;
  stubs.analyze.mockImplementationOnce(() => new Promise((resolve) => {
    resolveVision = resolve;
  }));
  start();
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("button", { name: "Suggest with vision AI" }));
  await screen.findByRole("progressbar", { name: /waiting for the vision model/i });
  expect(screen.getByText(/^Elapsed.*seconds$/)).toBeTruthy();
  await waitFor(() => expect(stubs.analyze).toHaveBeenCalledOnce());
  fireEvent.click(screen.getByRole("button", { name: "Stop waiting" }));
  fireEvent.click(screen.getByRole("button", { name: "Extract dark contours locally" }));
  await screen.findByText("Two patches");
  await act(async () => resolveVision({ ...response, message: "Late vision response" }));
  expect(screen.queryByText("Late vision response")).toBeNull();
});

it("keeps the old contour after an out-of-frame drag and confirms the next valid edit", async () => {
  start();
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("button", { name: "Extract dark contours locally" }));
  await screen.findByText("Two patches");
  fireEvent.click(screen.getByRole("checkbox", { name: "Right eye patch" }));

  const overlay = screen.getByRole("img", { name: "Eye patch contour editor" });
  vi.spyOn(overlay, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, width: 1000, height: 1000,
  } as DOMRect);
  Object.defineProperty(overlay, "setPointerCapture", { value: vi.fn() });
  const polygon = overlay.querySelector("polygon[data-side=left]")!;
  const original = polygon.getAttribute("points");
  function dragTo(x: number) {
    fireEvent(polygon, new MouseEvent("pointerdown", {
      bubbles: true, clientX: 700, clientY: 490, button: 0,
    }));
    fireEvent(overlay, new MouseEvent("pointermove", {
      bubbles: true, clientX: x, clientY: 490,
    }));
    fireEvent(overlay, new MouseEvent("pointerup", {
      bubbles: true, clientX: x, clientY: 490,
    }));
  }

  dragTo(999);
  expect(screen.getByRole("alert").textContent).toMatch(/leaves the view/);
  expect(polygon.getAttribute("points")).toBe(original);
  expect(stubs.invoke).not.toHaveBeenCalledWith("apply_reference_regions", expect.anything());

  dragTo(495);
  expect(polygon.getAttribute("points")).not.toBe(original);
  fireEvent.click(screen.getByRole("button", { name: "Confirm selected regions" }));
  await waitFor(() => expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", {
    tabId: 5,
    revision: 11,
    regions: [{ name: "Left eye patch", faceIndices: [0] }],
  }));
});

it("explains an empty contour result and keeps confirmation unavailable", async () => {
  stubs.local.mockReturnValue({ message: "", patches: [] });
  start();
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("button", { name: "Extract dark contours locally" }));

  expect((await screen.findByRole("alert")).textContent).toMatch(/No usable patch outline/);
  const confirm = screen.getByRole<HTMLButtonElement>("button", { name: "Confirm selected regions" });
  expect(confirm.disabled).toBe(true);
  fireEvent.click(confirm);
  expect(stubs.invoke).not.toHaveBeenCalledWith("apply_reference_regions", expect.anything());
});

it("confirms a single visible eye after a centre and an edge pick", async () => {
  stubs.local.mockReturnValue({
    ...response,
    patches: [{ ...response.patches[0], targetAnchor: null }],
  });
  const close = start();
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("button", { name: "Extract dark contours locally" }));
  const overlay = await screen.findByRole("img", { name: "Eye patch contour editor" });
  vi.spyOn(overlay, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, width: 1000, height: 1000,
  } as DOMRect);
  const confirm = screen.getByRole<HTMLButtonElement>("button", { name: "Confirm selected regions" });
  const pick = (x: number, y: number) => fireEvent(overlay, new MouseEvent("pointerdown", {
    bubbles: true, clientX: x, clientY: y, button: 0,
  }));

  expect(screen.queryByRole("checkbox", { name: "Right eye patch" })).toBeNull();
  pick(700, 500);
  expect(confirm.disabled).toBe(true);
  pick(750, 450);
  expect(confirm.disabled).toBe(false);
  fireEvent.click(confirm);
  await waitFor(() => expect(close).toHaveBeenCalledOnce());
  expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", {
    tabId: 5,
    revision: 11,
    regions: [{ name: "Left eye patch", faceIndices: [2] }],
  });
});

it("previews and commits two named semantic parts without entering the eye workflow", async () => {
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation((cmd, params) => {
    if (cmd !== "analyze_semantic_reference") return original(cmd, params);
    expect(params).toMatchObject({
      references: [{ dataUrl: "data:image/png;base64,abc", view: "unknown" }],
      targetDataUrl: "data:image/png;base64,numbered", partIds: [1, 2],
      focus: "yellow lid and black faceplate",
    });
    return Promise.resolve({
      subject: "Exaid tissue box", category: "prop", message: "",
      regions: [
        { name: "Yellow lid", kind: "part", color: "#FDCF35", evidence: { image: 1, point: [.5,.2] }, partIds: [2], contour: [], anchor: null },
        { name: "Black faceplate", kind: "part", color: "#232323", evidence: { image: 1, point: [.5,.6] }, partIds: [1], contour: [], anchor: null },
      ],
    });
  });
  const close = start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.change(screen.getByLabelText("Parts to look for"), {
    target: { value: "yellow lid and black faceplate" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Suggest semantic regions" }));
  await screen.findByRole("checkbox", { name: "Black faceplate" });
  expect(screen.getByText("Visible faces 2,0,1")).toBeTruthy();
  expect(stubs.invoke.mock.calls.some(([command]) => command === "detect_eye_regions_auto")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Confirm selected regions" }));
  await waitFor(() => expect(close).toHaveBeenCalledOnce());
  expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", {
    tabId: 5, revision: 11,
    regions: [
      { name: "Yellow lid", faceIndices: [2] },
      { name: "Black faceplate", faceIndices: [0, 1] },
    ],
  });
});


it("invalidates white lower-jaw candidate when the focus changes to black faceplate", async () => {
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation((cmd, params) => {
    if (cmd !== "analyze_semantic_reference") return original(cmd, params);
    return Promise.resolve({
      subject: "Exaid tissue box", category: "prop", message: "",
      regions: [
        { name: "White lower jaw plate", kind: "part", color: "#F2F2F2", evidence: { image: 1, point: [.5,.6] }, partIds: [1], contour: [], anchor: null },
      ],
    });
  });
  start("semantic");
  await screen.findByAltText("panda.png");
  const focus = screen.getByLabelText("Parts to look for");
  fireEvent.change(focus, { target: { value: "white lower jaw plate" } });
  fireEvent.click(screen.getByRole("button", { name: "Suggest semantic regions" }));
  await screen.findByRole("checkbox", { name: "White lower jaw plate" });
  const confirm = screen.getByRole<HTMLButtonElement>("button", { name: "Confirm selected regions" });
  expect(confirm.disabled).toBe(false);
  fireEvent.change(focus, { target: { value: "black faceplate" } });
  expect(confirm.disabled).toBe(true);
  expect(screen.queryByRole("checkbox", { name: "White lower jaw plate" })).toBeNull();
});

it("stops a confirmed mirrored project photo from entering the assembly recognition request", async () => {
  stubs.binding.mockResolvedValue({ mesh, revision: 11, hidden: [], authoredAssembly: [{}] });
  stubs.assembly.mockResolvedValue({ ...mesh, faceCount: 7 });
  stubs.parity.mockResolvedValue(["reflected"]);
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  start("semantic");
  fireEvent.click(await screen.findByRole("button", { name: "Show assembly placement" }));
  await screen.findByRole("button", { name: "Back to print layout" });
  const analyze = screen.getByRole("button", { name: "Suggest semantic regions" });
  await waitFor(() => expect((analyze as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(analyze);
  await screen.findByText("The reference is a mirror of the original project photo. Use the original orientation.");
  expect(stubs.assembly).toHaveBeenCalledWith(5, 11, 3, false);
  expect(stubs.parity).toHaveBeenCalledWith(5, 11, ["data:image/png;base64,abc"]);
  expect(stubs.invoke).not.toHaveBeenCalledWith("analyze_semantic_reference", expect.anything());
});

it("adds disjoint whole parts from another assembly view without replacing the first selection", async () => {
  stubs.binding.mockResolvedValue({ mesh, revision: 11, hidden: [], authoredAssembly: [{}] });
  stubs.assembly.mockResolvedValue({ ...mesh, faceCount: 7 });
  stubs.parity.mockResolvedValue(["direct"]);
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  const original = stubs.invoke.getMockImplementation()!;
  const suggestion = (name: string, id: number) => ({ name, kind: "part", color: "#22AA11",
    evidence: { image: 1, point: [.5,.6] }, partIds: [id], contour: [], anchor: null });
  const results = [ [suggestion("First strip", 1)],
    [suggestion("Duplicate strip name", 1), suggestion("Other strip", 2)] ];
  let finishLate: ((reply: unknown) => void) | undefined;
  stubs.invoke.mockImplementation((cmd, params) => {
    if (cmd !== "analyze_semantic_reference") return original(cmd, params);
    if (results.length) return Promise.resolve({ subject: "box", category: "object", message: "", regions: results.shift() });
    return new Promise(resolve => { finishLate = resolve; });
  });
  start("semantic");
  fireEvent.click(await screen.findByRole("button", { name: "Show assembly placement" }));
  await screen.findByRole("button", { name: "Back to print layout" });
  const analyze = screen.getByRole<HTMLButtonElement>("button", { name: "Suggest semantic regions" });
  await waitFor(() => expect(analyze.disabled).toBe(false));
  fireEvent.click(analyze);
  await screen.findByRole("checkbox", { name: "First strip" });
  fireEvent.click(screen.getByRole("button", { name: "Add suggestions from this view" }));
  await screen.findByRole("checkbox", { name: "Other strip" });
  expect(screen.queryByRole("checkbox", { name: "Duplicate strip name" })).toBeNull();
  expect(screen.getByRole("checkbox", { name: "First strip" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Add suggestions from this view" }));
  await waitFor(() => expect(finishLate).toBeDefined());
  fireEvent.click(screen.getByRole("button", { name: "Stop waiting" }));
  await act(async () => finishLate?.({ subject: "", category: "", message: "", regions: [] }));
  expect(screen.getByRole("checkbox", { name: "First strip" })).toBeTruthy();
  expect(screen.getByRole("checkbox", { name: "Other strip" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Confirm selected regions" }));
  await waitFor(() => expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", expect.objectContaining({
    regions: [{ name: "First strip", faceIndices: [0,1] }, { name: "Other strip", faceIndices: [2] }],
  })));
});

it("confirms a relief suggestion using only its exact returned mesh faces", async () => {
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  stubs.relief.mockResolvedValue([{ id: "0", name: "Central recess", kind: "detail", color: null,
    evidence: { image: 1, point: [.48,.52] }, partIds: [1], contour: [], anchor: null,
    geometryRelief: true, faceIndices: [1], accepted: true }]);
  start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.change(screen.getByLabelText("Parts to look for"), { target: { value: "Central recess" } });
  fireEvent.click(screen.getByRole("button", { name: "Suggest relief surfaces" }));
  await screen.findByRole("checkbox", { name: "Central recess" });
  fireEvent.click(screen.getByRole("button", { name: "Show evidence" }));
  expect(screen.getByAltText("Reference evidence")).toBeTruthy();
  expect(stubs.invoke).not.toHaveBeenCalledWith("analyze_semantic_reference", expect.anything());
  fireEvent.click(screen.getByRole("button", { name: "Confirm selected regions" }));
  await waitFor(() => expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", expect.objectContaining({
    regions: [{ name: "Central recess", faceIndices: [1] }],
  })));
});

it("can recognize a split model from its source positions without using print-layout camera evidence", async () => {
  stubs.binding.mockResolvedValue({ mesh, revision: 11, hidden: [], authoredAssembly: [
    { toObjectSpace: Array(12).fill(0) }, { toObjectSpace: Array(12).fill(0) },
  ] });
  stubs.assembly.mockResolvedValue(mesh);
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  start("semantic");
  fireEvent.click(await screen.findByRole("button", { name: "Preview source positions" }));
  await screen.findByRole("button", { name: "Back to print layout" });
  expect(stubs.assembly).toHaveBeenCalledWith(5, 11, 3, true);
  const analyze = screen.getByRole<HTMLButtonElement>("button", { name: "Suggest semantic regions" });
  await waitFor(() => expect(analyze.disabled).toBe(false));
  fireEvent.click(analyze);
  await waitFor(() => expect(stubs.invoke).toHaveBeenCalledWith("analyze_semantic_reference", expect.anything()));
  expect(stubs.parity).not.toHaveBeenCalled();
});

it.each([true, false])("keeps the structural preview separate from semantic naming (matched=%s)", async (matched) => {
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation((cmd, params) => {
    if (cmd !== "check_reference_structure") return original(cmd, params);
    return Promise.resolve({ matched, subject: "Fixture", base: matched, excluded: [] });
  });
  const received = vi.fn();
  vi.stubGlobal("Worker", class {
    onmessage?: (event: unknown) => void;
    postMessage(job: unknown) {
      received(job);
      this.onmessage?.({ data: { band: [
        { kind: "piece", faceIndices: [0, 1] }, { kind: "piece", faceIndices: [2] },
      ] } });
    }
    terminate() {}
  });
  const close = start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("button", { name: "Check parts and base with AI" }));
  await screen.findByText(matched ? "Fixture" : "Geometry only");
  expect(received).toHaveBeenCalledWith(expect.objectContaining({ mode: "structure", base: matched }));
  expect(screen.queryByRole("button", { name: "Adjust parts" })).toBeNull();
  expect(screen.getByText("Visible faces 0,1,2")).toBeTruthy();
  fireEvent.click(screen.getByRole("checkbox", { name: "Piece 2" }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm selected regions" }));
  await waitFor(() => expect(close).toHaveBeenCalledOnce());
  expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", {
    tabId: 5, revision: 11, regions: [{ name: "Piece 1", faceIndices: [0, 1] }],
  });
});

function setupFigurePreview() {
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  Object.assign(document.createElement("canvas").getContext("2d")!, {
    beginPath() {}, arc() {}, fill() {}, stroke() {}, fillText() {},
  });
  vi.stubGlobal("Worker", class {
    onmessage?: (event: unknown) => void;
    postMessage() { this.onmessage?.({data: {band: [[0,1],[.7,0]]}}); }
    terminate() {}
  });
}

it("skips the detail call for terminal layers and allows manual changes across layers", async () => {
  setupFigurePreview();
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation(async (cmd, params) => {
    if (cmd === "check_figure_reference") return { matched: true, excluded: [] };
    if (cmd === "classify_figure_points") return {
      layout: "fragments", evidence: ["outline", "crest"], layers: { wing: [1, 2, 3] },
    };
    if (cmd === "grow_figure_regions") {
      expect(params.input.labels).toEqual(["wing", "wing", "wing"]);
      return [{ part: "wing", seeds: [1, 2, 3], faceIndices: [0, 1, 2] }];
    }
    return original(cmd, params);
  });
  start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("checkbox", { name: /Hierarchical figure recognition/ }));
  fireEvent.click(screen.getByRole("button", { name: "AI figure regions (experimental)" }));
  const selector = await screen.findByLabelText("Change category · Wing");
  fireEvent.change(selector, { target: { value: "armor" } });
  expect(screen.getByText(/Gear · 3 faces/)).toBeTruthy();
  expect(stubs.invoke.mock.calls.filter(([name]) => name === "classify_figure_points")).toHaveLength(1);
});

it("previews a figure and corrects one label without changing its geometry or sending another request", async () => {
  setupFigurePreview();
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation(async (cmd, params) => {
    if (cmd === "check_figure_reference") {
      expect(params.references).toHaveLength(2);
      return { matched: true, excluded: [1] };
    }
    if (cmd === "classify_figure_points") {
      expect(params.references.map((r: {view: string}) => r.view)).toEqual(["side"]);
      expect(params.points).toEqual([[50, 30], [100, 80], [160, 90]]);
      if (params.parents === null) return {
        layout: "figure", evidence: ["pose", "boots"], layers: { body: [1, 3], clothing: [2, 3] },
      };
      expect(params.parents.dots).toMatchObject([{ layer: "body" }, { layer: "clothing" }, null]);
      return { regions: { face: [1], jacket: [2] } };
    }
    if (cmd === "grow_figure_regions") {
      expect(params).toMatchObject({ revision:11,tabId:5,input:{faces:[0,2,1],labels:["face","jacket",null],spacing:10} });
      return [{part:"face",seeds:[1],faceIndices:[0,1]},{part:"jacket",seeds:[2],faceIndices:[2]}];
    }
    return original(cmd,params);
  });
  const close = start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.change(screen.getByLabelText("Add reference images"), {
    target: { files: [new File(["b"], "side.png", { type: "image/png" })] },
  });
  await screen.findByAltText("side.png");
  fireEvent.change(screen.getByLabelText("View for side.png"), { target: { value: "side" } });
  fireEvent.click(screen.getByRole("checkbox", { name: /Hierarchical figure recognition/ }));
  fireEvent.click(screen.getByRole("button", {name:"AI figure regions (experimental)"}));
  await screen.findByText(/Conflicting landmarks skipped: 1/);
  const selector = await screen.findByLabelText("Change category · Outer garment");
  fireEvent.change(selector,{target:{value:"hand"}});
  fireEvent.click(screen.getByRole("checkbox",{name:"Face"}));
  expect(screen.getByText("Visible faces 2")).toBeTruthy();
  expect(stubs.invoke.mock.calls.filter(([name])=>name==="classify_figure_points")).toHaveLength(2);
  fireEvent.click(screen.getByRole("button",{name:"Confirm selected regions"}));
  await waitFor(()=>expect(close).toHaveBeenCalledOnce());
  expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", {
    tabId:5,revision:11,regions:[{name:"Hand",faceIndices:[2]}],
  });
});

it("rejects a mismatched figure before submitting marked views or growing regions", async () => {
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "" });
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation(async (cmd, params) => {
    if (cmd === "check_figure_reference") return { matched: false, excluded: [1] };
    return original(cmd, params);
  });
  start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("button", { name: "AI figure regions (experimental)" }));
  await screen.findByText(/Insufficient agreement/);
  expect(stubs.invoke.mock.calls.map(([cmd]) => cmd)).not.toContain("classify_figure_points");
  expect(stubs.invoke.mock.calls.map(([cmd]) => cmd)).not.toContain("grow_figure_regions");
});

it("defaults to direct figure recognition with one classification after verification", async () => {
  setupFigurePreview();
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation(async (cmd, params) => {
    if (cmd === "check_figure_reference") {
      expect(params.hierarchical).toBe(false);
      return { matched: true, excluded: [] };
    }
    if (cmd === "classify_figure_points") {
      expect(params).toMatchObject({ points: null, parents: null });
      return { layout: "figure", evidence: ["pose", "boots"], regions: { hand: [1, 2], arm: [2] } };
    }
    if (cmd === "grow_figure_regions") {
      expect(params.input.labels).toEqual(["hand", null, null]);
      return [{ part: "hand", seeds: [1], faceIndices: [0] }];
    }
    return original(cmd, params);
  });
  start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("button", { name: "AI figure regions (experimental)" }));
  await screen.findByLabelText("Change category · Hand");
  expect(stubs.invoke.mock.calls.filter(([name]) => name === "classify_figure_points")).toHaveLength(1);
});

it("keeps uncertain sleeves and fine details out of confirmation until selected", async () => {
  setupFigurePreview();
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation(async (cmd, params) => {
    if (cmd === "check_figure_reference") return { matched: true, excluded: [] };
    if (cmd === "classify_figure_points") {
      if (!params.parents) return {
        layout: "figure", traits: ["chibi", "partialArmor"], evidence: ["fringe", "outfit"],
        layers: { body: [1, 2], gear: [3] }, zones: { head: [1], arm: [2, 3] },
      };
      expect(params.parents.traits).toEqual(["chibi", "partialArmor"]);
      return { regions: { eyebrow: [1], sleeve: [2], bracer: [3] } };
    }
    if (cmd === "grow_figure_regions") return [
      { part: "eyebrow", seeds: [1], faceIndices: [0] },
      { part: "sleeve", seeds: [2], faceIndices: [2] },
      { part: "bracer", seeds: [3], faceIndices: [1] },
    ];
    return original(cmd, params);
  });
  const close = start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("checkbox", { name: /Hierarchical figure recognition/ }));
  fireEvent.click(screen.getByRole("button", { name: "AI figure regions (experimental)" }));
  const brow = await screen.findByRole("checkbox", { name: "Eyebrow" });
  expect((brow as HTMLInputElement).checked).toBe(false);
  expect((screen.getByRole("checkbox", { name: "Sleeve" }) as HTMLInputElement).checked).toBe(false);
  fireEvent.click(brow);
  fireEvent.click(screen.getByRole("button", { name: "Confirm selected regions" }));
  await waitFor(() => expect(close).toHaveBeenCalledOnce());
  expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", {
    tabId: 5, revision: 11, regions: [{ name: "Eyebrow", faceIndices: [0] }, { name: "Arm armor", faceIndices: [1] }],
  });
});

it("refines a bust independently of its pedestal and leaves section caps unlabeled", async () => {
  setupFigurePreview();
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation(async (cmd, params) => {
    if (cmd === "check_figure_reference") return { matched: true, excluded: [] };
    if (cmd === "classify_figure_points") {
      if (!params.parents) return {
        layout: "figure", extent: "bust", evidence: ["visor", "crest"], traits: ["fullArmor"],
        layers: { gear: [1, 3], base: [2] }, zones: { head: [1], torso: [3] }, sealed: [1], cutSurfaces: [3],
      };
      expect(params.parents).toMatchObject({ extent: "bust", dots: [{ sealed: true }, null, null] });
      return { regions: { visor: [1], breastplate: [3] } };
    }
    if (cmd === "grow_figure_regions") {
      expect(params.input.labels).toEqual(["visor", "base", null]);
      return [{part:"visor",seeds:[1],faceIndices:[0]}, {part:"base",seeds:[2],faceIndices:[2]}];
    }
    return original(cmd, params);
  });
  start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.click(screen.getByRole("checkbox", { name: /Hierarchical figure recognition/ }));
  fireEvent.click(screen.getByRole("button", { name: "AI figure regions (experimental)" }));
  await screen.findByText(/Bust.*Full armor.*Cut or mating surface markers skipped: 1/);
});

it("uses a manual waist-up extent even if a full-length photo misleads the model", async () => {
  setupFigurePreview();
  const original = stubs.invoke.getMockImplementation()!;
  stubs.invoke.mockImplementation(async (cmd, params) => {
    if (cmd === "check_figure_reference") return { matched: true, excluded: [] };
    if (cmd === "classify_figure_points") {
      expect(params.scope).toBe("upperBody");
      return { layout: "figure", extent: "whole", evidence: ["crest", "sleeve"], regions: { hand: [1], leg: [2] } };
    }
    if (cmd === "grow_figure_regions") {
      expect(params.input.labels).toEqual(["hand", null, null]);
      expect(params.input.sectionUp).toEqual([0,0,1]);
      return [{part:"hand",seeds:[1],faceIndices:[0]}];
    }
    return original(cmd, params);
  });
  start("semantic");
  await screen.findByAltText("panda.png");
  fireEvent.change(screen.getByRole("combobox", { name: /Figure extent/ }), { target: { value: "upperBody" } });
  fireEvent.click(screen.getByRole("button", { name: "AI figure regions (experimental)" }));
  await screen.findByText(/Upper body.*Conflicting landmarks skipped: 1/);
});

it("previews plate geometry with no images, provider or assembly and only applies checked regions", async () => {
  const close = vi.fn();
  stubs.invoke.mockResolvedValueOnce([5, 5, 7]);
  render(<ReferenceDialog tab={5} mesh={mesh} axes={axes as any} onClose={close} />);
  const local = screen.getByText("Segment mesh locally") as HTMLButtonElement;
  await waitFor(() => expect(local.disabled).toBe(false));
  fireEvent.click(local);
  await screen.findByText("2 / 2 selected");
  expect(stubs.invoke.mock.calls).toEqual([["reference_geometry_labels", {tabId: 5, revision: 11, localOnly: true}]]);
  expect(stubs.analyze).not.toHaveBeenCalled();
  expect(screen.queryByText("Suggest names and merges")).toBeNull();
  expect(screen.getByText("Visible faces 0,1,2")).toBeTruthy();
  fireEvent.click(screen.getByText(/Part 1 · Geometry region 2/));
  expect(screen.getByText("Visible faces 0,1")).toBeTruthy();
  fireEvent.click(screen.getByText("Confirm selected regions"));
  await waitFor(() => expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", {
    tabId: 5, revision: 11, regions: [{name: "Part 1 · Geometry region 1", faceIndices: [0,1]}],
  }));
  expect(close).toHaveBeenCalled();
});

it("discards late local results after stopping and rejects a mismatched face count", async () => {
  let finish!: (x: number[]) => void;
  stubs.invoke.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce([1,2]);
  render(<ReferenceDialog tab={5} mesh={mesh} axes={axes as any} onClose={vi.fn()} />);
  const local = screen.getByText("Segment mesh locally") as HTMLButtonElement;
  await waitFor(() => expect(local.disabled).toBe(false));
  fireEvent.click(local);
  await waitFor(() => expect(stubs.invoke).toHaveBeenCalled());
  fireEvent.click(screen.getByText("Stop waiting"));
  await act(async () => finish([1,2,3]));
  expect(screen.queryByText("3 / 3 selected")).toBeNull();
  fireEvent.click(local);
  await screen.findByText("Mesh mismatch. Reopen the preview.");
  expect((screen.getByText("Confirm selected regions") as HTMLButtonElement).disabled).toBe(true);
});

async function startWhiteReview(labels = [5,5,7]) {
  vi.stubGlobal("Worker", class {
    onmessage!: (event: unknown) => void;
    postMessage(job: any) {
      const bounds = Object.fromEntries(job.groups.map((g:any)=>[g.id,[0,0,0,100,100,100]]));
      this.onmessage({data:{band:job.mode==="white-topology" ? {bounds,joins:[]} : []}});
    }
    terminate() {}
  });
  stubs.invoke.mockResolvedValueOnce(labels);
  render(<ReferenceDialog tab={5} mesh={mesh} axes={axes as any} onClose={vi.fn()} />);
  const local = screen.getByText("Segment mesh locally") as HTMLButtonElement;
  await waitFor(() => expect(local.disabled).toBe(false));
  fireEvent.click(local);
  fireEvent.click(await screen.findByText("Configure mesh recognition"));
  fireEvent.click(screen.getByText("test provider"));
  fireEvent.click(screen.getByRole("button", { name: /vision providers/i }));
  expect(stubs.invoke.mock.calls).toHaveLength(1);
  return screen.getByText("Identify mesh parts with AI");
}

it("sends renders only on request and commits a corroborated name only on confirmation", async () => {
  const button = await startWhiteReview();
  const response = {parts:[[1,"saddle"],[2,"invisible"]],split:[]};
  stubs.invoke.mockResolvedValueOnce(response).mockResolvedValueOnce(response);
  fireEvent.click(button);
  await screen.findByText("Multi-view mesh review");
  expect(stubs.invoke.mock.calls.slice(1)).toEqual(["front","rear"].map(image => [
    "inspect_white_mesh", {images:[image], visible:[[1]], boxes:[[1,0,0,0,100,100,100]],links:[],language:"en",config:expect.any(Object),detail:false},
  ]));
  expect((screen.getByLabelText("Region name 1") as HTMLSelectElement).value).toBe("saddle");
  fireEvent.click(screen.getByText("Confirm selected regions"));
  await waitFor(() => expect(stubs.invoke).toHaveBeenCalledWith("apply_reference_regions", {
    tabId:5,revision:11,regions:[{name:"saddle",faceIndices:[0,1]},
      {name:"Part 1 · Geometry region 2",faceIndices:[2]}],
  }));
});

it("stops before the next request and keeps the local selection after a late answer", async () => {
  const button = await startWhiteReview();
  let finish!: (x: unknown) => void;
  stubs.invoke.mockImplementationOnce(() => new Promise(resolve => {finish=resolve;}));
  fireEvent.click(button);
  await waitFor(() => expect(stubs.invoke).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByText("Stop waiting"));
  await act(async () => finish({parts:[[1,"saddle"]],split:[]}));
  expect(screen.getByText("2 / 2 selected")).toBeTruthy();
  expect(stubs.invoke.mock.calls.filter(([cmd]) => cmd === "inspect_white_mesh")).toHaveLength(1);
  const requestId = stubs.invoke.mock.calls[1][1].config.requestId;
  expect(requestId).toMatch(/^[a-f0-9]{32}$/);
  expect(stubs.invoke).toHaveBeenCalledWith("cancel_reference_vision", {requestId});
  expect(screen.queryByText("Multi-view mesh review")).toBeNull();
});

it("keeps a restarted mesh review when the cancelled request answers after repeated clicks", async () => {
  const button = await startWhiteReview();
  let finish!: (x: unknown) => void;
  stubs.invoke.mockImplementationOnce(() => new Promise(resolve => {finish=resolve;}));
  act(() => {
    fireEvent.click(button);
    fireEvent.click(button);
  });
  await waitFor(() => expect(stubs.invoke).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByText("Stop waiting"));
  const newAnswer = {parts:[[1,"saddle"]],split:[]};
  stubs.invoke.mockResolvedValueOnce(newAnswer).mockResolvedValueOnce(newAnswer);
  fireEvent.click(screen.getByText("Identify mesh parts with AI"));
  await screen.findByText("Multi-view mesh review");
  await act(async () => finish({parts:[[1,"old review"]],split:[]}));
  expect((screen.getByLabelText("Region name 1") as HTMLSelectElement).value).toBe("saddle");
  const inspections = stubs.invoke.mock.calls.filter(([cmd]) => cmd === "inspect_white_mesh");
  expect(inspections).toHaveLength(3);
  const [old, retry, review] = inspections.map(([, payload]) => payload.config.requestId);
  expect(old).not.toBe(retry);
  expect(review).toBe(retry);
  expect(stubs.invoke.mock.calls.filter(([cmd]) => cmd === "cancel_reference_vision"))
    .toEqual([["cancel_reference_vision", {requestId:old}]]);
});

it("offers a second look at a single glued region without applying a no-op", async () => {
  const button = await startWhiteReview([1,1,1]);
  stubs.invoke.mockRejectedValueOnce(Error("offline"));
  fireEvent.click(button);
  await screen.findByText(/Original regions kept/);
  expect((screen.getByText("Confirm selected regions") as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText("1 / 1 selected")).toBeTruthy();
});

it("keeps the current profile's recovery action after a different profile finishes saving", async () => {
  editProvider("custom", { endpoint: "https://example.test/v1", model: "vision", apiKey: "fixture" });
  let completeSave!: () => void;
  stubs.invoke.mockImplementation(async cmd => {
    if (cmd === "save_vision_credential")
      return new Promise<void>(resolve => { completeSave = resolve; });
    if (cmd === "load_vision_credential") throw Error("Credential store unavailable");
    throw Error(cmd);
  });
  render(<ReferenceDialog tab={5} mesh={mesh} axes={axes as any} onClose={vi.fn()} />);
  const panel = screen.getByRole("button", { name: /vision providers/i });
  fireEvent.click(panel);
  fireEvent.click(await screen.findByText("save profile"));
  fireEvent.click(panel);
  fireEvent.click(panel);
  fireEvent.click(screen.getByText("switch provider"));
  await screen.findByText("Retry loading key");
  await act(async () => completeSave());
  expect(screen.getByText("Retry loading key")).toBeTruthy();
  expect(screen.queryByText("save profile")).toBeNull();
});

it.each(["Escape", "toggle", "reopen", "failure", "save", "other profile"])(
  "tracks a pending profile write across %s",
  async scenario => {
    stubs.realSettings = true;
    const id = createCustomProvider("Temporary gateway");
    rememberProvider(id, { endpoint: "https://temporary.test/v1", model: "vision", apiKey: "fixture" });
    let finish!: () => void;
    stubs.invoke.mockImplementation(async cmd => {
      if (cmd !== "save_vision_credential") throw Error(cmd);
      return new Promise<void>((resolve, reject) => {
        finish = () => scenario === "failure" ? reject(Error("Delete failed")) : resolve();
      });
    });
    const open = () => render(<ReferenceDialog tab={5} mesh={mesh} axes={axes as any} onClose={vi.fn()} />);
    const view = open();
    fireEvent.change(view.container.querySelector("input[type=file]")!, {
      target: { files: [new File(["image"], "ready.png", { type: "image/png" })] },
    });
    await screen.findByAltText("ready.png");
    await waitFor(() => expect((screen.getByText("Suggest semantic regions") as HTMLButtonElement).disabled).toBe(false));
    const panel = () => screen.getByRole("button", { name: /vision providers/i });
    fireEvent.click(panel());
    const action = await screen.findByRole("button", { name: scenario === "save" ? "Save configuration" : "Remove profile" });
    await waitFor(() => expect(action.closest("fieldset")!.disabled).toBe(false));
    fireEvent.click(action);
    expect(finish).toBeTypeOf("function");
    if (scenario === "other profile") {
      view.unmount();
      rememberProvider("astra", { providerType: "astra", endpoint: "", model: "second", apiKey: "" });
      open();
      fireEvent.click(panel());
      await act(async () => finish());
      expect((screen.getByLabelText("Provider profile") as HTMLSelectElement).value).toBe("astra");
      expect((screen.getByLabelText("Astra model ID") as HTMLInputElement).value).toBe("second");
      return;
    }
    if (scenario === "reopen" || scenario === "save") {
      view.unmount();
      open();
    } else if (scenario === "toggle") fireEvent.click(panel());
    else fireEvent(screen.getByRole("dialog"), new Event("cancel", { cancelable: true }));
    expect(screen.queryByLabelText("Provider profile")).toBeNull();
    const suggest = screen.getByText("Set up vision provider") as HTMLButtonElement;
    expect(suggest.disabled).toBe(true);
    fireEvent.click(suggest);
    expect(stubs.invoke).toHaveBeenCalledTimes(1);
    fireEvent.click(panel());
    expect(screen.getByLabelText("Provider profile").closest("fieldset")!.disabled).toBe(true);
    await act(async () => finish());
    if (scenario === "failure" || scenario === "save") {
      if (scenario === "failure") expect(await screen.findByText(/previous removal did not complete/i)).toBeTruthy();
      expect((screen.getByLabelText("Provider profile") as HTMLSelectElement).value).toBe(id);
      expect(screen.getByLabelText("Provider profile").closest("fieldset")!.disabled).toBe(false);
    } else {
      expect((screen.getByLabelText("Provider profile") as HTMLSelectElement).value).toBe("custom");
      expect((screen.getByLabelText(/API key/i) as HTMLInputElement).value).toBe("");
      expect(screen.queryByRole("option", { name: "Temporary gateway" })).toBeNull();
      expect(screen.queryByText(/temporary\.test/)).toBeNull();
    }
  },
);

it.each(["save", "remove"])("reports a late %s failure only on the affected profile until retry succeeds", async action => {
  stubs.realSettings = true;
  const id = createCustomProvider("Retry gateway");
  rememberProvider(id, { endpoint: "https://retry.test/v1", model: "vision", apiKey: "fixture" });
  let fail!: () => void;
  stubs.invoke.mockImplementationOnce(() => new Promise<void>((_, reject) => {
    fail = () => reject(Error("sensitive diagnostic"));
  }));
  const open = () => {
    const view = render(<ReferenceDialog tab={5} mesh={mesh} axes={axes as any} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /vision providers/i }));
    return view;
  };
  const button = () => screen.getByRole("button", { name: action === "save" ? "Save configuration" : "Remove profile" });
  const message = action === "save" ? /previous save did not complete/i : /previous removal did not complete/i;
  const view = open();
  await waitFor(() => expect(button().closest("fieldset")!.disabled).toBe(false));
  fireEvent.click(button());
  view.unmount();
  await act(async () => fail());
  const next = open();
  expect(await screen.findByText(message)).toBeTruthy();
  expect(screen.queryByText(/sensitive diagnostic/)).toBeNull();
  const select = () => screen.getByLabelText("Provider profile") as HTMLSelectElement;
  await waitFor(() => expect(select().closest("fieldset")!.disabled).toBe(false));
  fireEvent.change(select(), { target: { value: "astra" } });
  expect(screen.queryByText(message)).toBeNull();
  await waitFor(() => expect(select().closest("fieldset")!.disabled).toBe(false));
  fireEvent.change(select(), { target: { value: id } });
  expect(await screen.findByText(message)).toBeTruthy();
  await waitFor(() => expect(button().closest("fieldset")!.disabled).toBe(false));
  let complete!: () => void;
  stubs.invoke.mockImplementationOnce(() => new Promise<void>(resolve => { complete = resolve; }));
  fireEvent.click(button());
  fireEvent.click(screen.getByRole("button", { name: /vision providers/i }));
  await act(async () => complete());
  fireEvent.click(screen.getByRole("button", { name: /vision providers/i }));
  await waitFor(() => expect(select().closest("fieldset")!.disabled).toBe(false));
  expect(screen.queryByText(message)).toBeNull();
  expect(select().value).toBe(action === "save" ? id : "custom");
  next.unmount();
  open();
  await waitFor(() => expect(select().closest("fieldset")!.disabled).toBe(false));
  expect(screen.queryByText(message)).toBeNull();
});

it.each(["zh", "en"] as const)("keeps a visible way back to regions after saving in %s", async language => {
  const zh = language === "zh";
  stubs.realSettings = true;
  useAppStore.setState({ language });
  rememberProvider("custom", { endpoint: "https://test.invalid/v1", model: "vision", apiKey: "fixture" });
  stubs.invoke.mockResolvedValueOnce(undefined);
  const { container } = render(<ReferenceDialog tab={5} mesh={mesh} axes={axes as any} onClose={vi.fn()} />);
  fireEvent.change(container.querySelector("input[type=file]")!, {
    target: { files: [new File(["image"], "ready.png", { type: "image/png" })] },
  });
  await screen.findByAltText("ready.png");
  const suggest = screen.getByText(zh ? "建议语义分区" : "Suggest semantic regions") as HTMLButtonElement;
  await waitFor(() => expect(suggest.disabled).toBe(false));
  const toggle = screen.getByRole("button", { name: zh ? /视觉服务/ : /Vision providers/ });
  fireEvent.click(toggle);
  fireEvent.click(screen.getByRole("button", { name: zh ? "保存配置" : "Save configuration" }));
  await screen.findByText(zh ? "已保存视觉服务" : "Vision provider saved");
  expect(suggest.disabled).toBe(true);
  expect(toggle.textContent).toContain(zh ? "返回分区" : "Back to regions");
  expect(toggle.closest("header")).toBeTruthy();
  expect(toggle.closest("#reference-provider-panel")).toBeNull();
  fireEvent.click(toggle);
  expect(document.activeElement).toBe(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  expect(suggest.disabled).toBe(false);
  expect(stubs.invoke).toHaveBeenCalledTimes(1);
  expect(stubs.analyze).not.toHaveBeenCalled();
});
