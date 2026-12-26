import { afterEach, expect, it, vi } from "vitest";
import { Matrix4, Mesh, PlaneGeometry } from "three";
import { MeshBVH } from "three-mesh-bvh";
import { useAppStore } from "../../store/appStore";
import { PaintTool } from "../../types/mesh";
import { SurfaceGuide } from "./surfaceGuide";
import { TraceCanvas, type Guide } from "./traceCanvas";
import { brushShells } from "./useBrushShells";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function stroke(y: number): Guide {
  return {
    points: [
      { faceId: 0, point: [-0.2, y, 0] },
      { faceId: 1, point: [0.2, y, 0] },
    ],
    tool: PaintTool.Brush,
    stops: [
      [255, 0, 0, 255],
      [0, 0, 255, 255],
    ],
    radius: 0.05,
  };
}

function setup(quality: "economy" | "standard" = "economy") {
  vi.useFakeTimers();
  const copy = vi.fn();
  const noop = () => {};
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) {
    return {
      canvas: this,
      setTransform: noop,
      clearRect: noop,
      beginPath: noop,
      moveTo: noop,
      lineTo: noop,
      stroke: noop,
      arc: noop,
      fill: noop,
      save: noop,
      restore: noop,
      setLineDash: noop,
      drawImage: copy,
      createLinearGradient: () => ({ addColorStop: noop }),
    } as unknown as CanvasRenderingContext2D;
  });
  const parent = document.createElement("div");
  const tip = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  parent.appendChild(tip);
  const layer = new TraceCanvas(parent, tip, 800, 600, 2, quality, noop);
  const mesh = new Mesh();
  const camera = new Matrix4();
  const update = (live: Guide | null, ...waiting: Guide[]) =>
    layer.update(live, new Map(waiting.map((job) => [job.points, job])), mesh, camera, 300, true);
  const layers = () => Array.from(parent.querySelectorAll("canvas"));
  return { copy, layers, layer, update, camera, mesh };
}

function setupSurface() {
  const scene = setup("standard");
  vi.spyOn(performance, "now").mockReturnValue(0);
  const geometry = new PlaneGeometry(2, 2);
  geometry.boundsTree = new MeshBVH(geometry);
  scene.mesh.geometry = geometry;
  brushShells.set(geometry, new Uint8Array(2));
  vi.spyOn(useAppStore, "getState").mockReturnValue({
    ...useAppStore.getState(),
    meshData: {
      vertices: Array.from(geometry.attributes.position.array),
      faces: Array.from(geometry.index!.array),
      segmentLabels: [0, 0], faceColors: [], faceCount: 2, segments: [],
      bbox: { min: [-1, -1, 0], max: [1, 1, 0] }, tabId: 1,
    },
  });
  const draw = vi.spyOn(SurfaceGuide.prototype, "draw").mockReturnValue(true);
  return { ...scene, draw, geometry };
}

it("skips surface sampling if the canvas is unavailable and retries on the next stroke", () => {
  const { layer, update, geometry, layers } = setupSurface();
  const sample = vi.spyOn(SurfaceGuide.prototype, "extend");
  vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValueOnce(null);
  update(stroke(0));
  update(null);
  expect(sample).not.toHaveBeenCalled();
  expect(layers()).toHaveLength(0);
  expect(vi.getTimerCount()).toBe(0);
  update(stroke(0.1));
  expect(sample).toHaveBeenCalledOnce();
  expect(layers()).toHaveLength(1);
  layer.dispose();
  geometry.dispose();
});

it("shares grid storage across close strokes and releases it with the idle layer", () => {
  const { update, layer, draw, geometry } = setupSurface();
  update(stroke(0));
  update(null);
  vi.advanceTimersByTime(350);
  update(stroke(0.1));
  update(null);
  vi.advanceTimersByTime(801);
  update(stroke(0.2));
  const grids = draw.mock.contexts.map((guide) => guide.grid);
  expect(grids).toHaveLength(3);
  expect(grids[0]).toBe(grids[1]);
  expect(grids[2] === grids[1]).toBe(false);
  layer.dispose();
  geometry.dispose();
});

it("keeps slicing the live trace when previous strokes cannot get a snapshot canvas", () => {
  const { layer, update, geometry, layers, draw } = setupSurface();
  const a = stroke(0), b = stroke(0.2);
  update(a);
  const sample = vi.spyOn(SurfaceGuide.prototype, "extend");
  let slices = 0;
  sample.mockImplementation((points) => points !== b.points || ++slices === 3);
  const context = vi.mocked(HTMLCanvasElement.prototype.getContext);
  context.mockClear().mockReturnValue(null);
  for (let i = 0; i < 10; i++) update(b, a);
  expect(context).toHaveBeenCalledOnce();
  expect(slices).toBe(3);
  expect(new Set(sample.mock.contexts).size).toBe(1);
  expect(draw).toHaveBeenCalledTimes(2);
  expect(layers()).toHaveLength(1);
  update(null, a);
  expect(draw).toHaveBeenCalledTimes(3);
  update(stroke(0.5), a);
  expect(context).toHaveBeenCalledTimes(2);
  layer.dispose();
  geometry.dispose();
});

it("shows single taps and keeps each one until the corresponding commit", () => {
  const { update, layers, layer } = setup();
  const a = stroke(0),
    b = stroke(0.5);
  a.points.length = b.points.length = 1;
  update(a);
  expect(layers()).toHaveLength(1);
  update(null, a, b);
  expect(layers()).toHaveLength(2);
  update(null, b);
  expect(layers()).toHaveLength(1);
  update(null);
  expect(layers()[0].style.visibility).toBe("hidden");
  layer.dispose();
});

it("keeps A on screen while B is pending and releases the idle bitmap", () => {
  const { update, copy, layers, layer } = setup();
  const a = stroke(0),
    b = stroke(0.5);
  update(null);
  expect(layers()).toHaveLength(0);
  update(a);
  update(null, a);
  const [full] = layers();
  update(b, a);
  update(null, a, b);
  const [frozen, current] = layers();
  expect(copy).toHaveBeenCalledOnce();
  expect(frozen.width).toBeLessThan(full.width / 2);
  expect(frozen.height).toBeLessThan(full.height / 2);
  expect(current).toBe(full);
  update(null, b);
  expect(layers()).toEqual([current]);
  expect(current.style.visibility).toBe("visible");
  update(null);
  expect(current.style.visibility).toBe("hidden");
  vi.advanceTimersByTime(801);
  expect(layers()).toHaveLength(0);
  layer.dispose();
});

it("restores the previous stroke on cancellation when the snapshot canvas was unavailable", () => {
  const { update, layers, copy, layer } = setup();
  const pending = stroke(0);
  update(pending);
  const [live] = layers();
  vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValueOnce(null);
  update(stroke(0.5), pending);
  update(null, pending);
  expect(layers()).toEqual([live]);
  expect(live.style.visibility).toBe("visible");
  update(stroke(0.25), pending);
  expect(copy).toHaveBeenCalledOnce();
  expect(layers()).toHaveLength(2);
  update(null);
  layer.dispose();
  expect(layers()).toHaveLength(0);
});

it("draws fast queued strokes but never replays a flat snapshot through a rotated model", () => {
  const { update, copy, layers, layer, camera } = setup();
  const a = stroke(0),
    b = stroke(0.5);
  update(null, a, b);
  const [original] = layers();
  expect(layers()).toHaveLength(2);
  camera.makeTranslation(0.1, 0, 0);
  update(null, a, b);
  expect(copy).toHaveBeenCalledTimes(1);
  expect(original.parentNode).toBeNull();
  expect(layers().every((c) => c.style.visibility === "hidden")).toBe(true);
  update(stroke(-0.3), a, b);
  expect(layers()).toHaveLength(1);
  expect(layers()[0].style.visibility).toBe("visible");
  layer.dispose();
  expect(layers()).toHaveLength(0);
  expect(vi.getTimerCount()).toBe(0);
});

it("cancels idle disposal when another stroke starts", () => {
  const { update, layers, layer } = setup();
  update(stroke(0));
  update(null);
  vi.advanceTimersByTime(700);
  update(stroke(0.4));
  vi.advanceTimersByTime(200);
  expect(layers()[0].style.visibility).toBe("visible");
  layer.dispose();
});
