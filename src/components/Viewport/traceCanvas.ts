import { Matrix4, Vector3, type Mesh } from "three";
import { MAX_GRADIENT_STOPS } from "../../utils/gradientPaint";
import { useAppStore } from "../../store/appStore";
import { originalFace } from "./brushBuffers";
import { brushShells } from "./useBrushShells";
import { visibleSurface } from "./surfacePick";
import { projectGuidePoint, SurfaceGuide } from "./surfaceGuide";
import {
  gradientGuideAppearance,
  MAX_GRADIENT_POINTS,
  writeGradientGuide,
  type GradientGesture,
} from "./gradientGesture";

export type Guide = Pick<GradientGesture, "tool" | "points" | "stops" | "radius">;
export type Waiting = ReadonlyMap<Guide["points"], Guide>;
type Rect = [number, number, number, number];
type Quality = "economy" | "standard" | "high";

// The plain trace also gives immediate feedback during the first depth samples.
class PlainTrace {
  private readonly vertices = new Float32Array((MAX_GRADIENT_POINTS + MAX_GRADIENT_STOPS) * 6);
  private readonly colors = new Float32Array(this.vertices.length);
  private readonly p = new Vector3();

  draw(ctx: CanvasRenderingContext2D, live: Guide, clip: Matrix4, width: number, height: number, stroke: number) {
    const { vertices, colors, p } = this;
    if (live.points.length === 1) {
      const [red, green, blue] = live.stops[0];
      projectGuidePoint(p.fromArray(live.points[0].point), clip, width, height);
      ctx.fillStyle = `rgb(${red},${green},${blue})`;
      ctx.beginPath();
      ctx.arc(p.x, p.y, stroke / 2, 0, Math.PI * 2);
      ctx.fill();
      return;
    }
    const rgb = (i: number) => `rgb(${colors[i] * 255},${colors[i + 1] * 255},${colors[i + 2] * 255})`;
    const count = writeGradientGuide(live, vertices, colors);
    if (!count) return;
    ctx.lineWidth = stroke;
    ctx.lineCap = "round";

    // Project each point once. Consecutive segments share their end points.
    for (let i = 0; i < count * 6; i += 3) {
      projectGuidePoint(p.fromArray(vertices, i), clip, width, height);
      vertices[i] = p.x;
      vertices[i + 1] = p.y;
    }
    for (let i = 0; i < count * 6;) {
      const x = vertices[i],
        y = vertices[i + 1];
      let end = i + 3;
      const dx = vertices[end] - x,
        dy = vertices[end + 1] - y;
      const length = Math.hypot(dx, dy);
      while (length > 0 && end + 6 < count * 6) {
        const cx = vertices[end + 6],
          cy = vertices[end + 7];
        const distance = Math.abs((cx - x) * dy - (cy - y) * dx) / length;
        if (distance > 0.65 || (cx - vertices[end]) * dx + (cy - vertices[end + 1]) * dy <= 0) break;
        end += 6;
      }
      const bx = vertices[end],
        by = vertices[end + 1];
      const span = Math.hypot(bx - x, by - y);
      if (span > 0) {
        const ramp = ctx.createLinearGradient(x, y, bx, by);
        ramp.addColorStop(0, rgb(i));
        for (let k = i + 3; k < end; k += 6) {
          const progress = Math.hypot(vertices[k] - x, vertices[k + 1] - y) / span;
          ramp.addColorStop(Math.min(1, progress), rgb(k));
        }
        ramp.addColorStop(1, rgb(end));
        ctx.strokeStyle = ramp;
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(bx, by);
        ctx.stroke();
      }
      i = end + 3;
    }
    if (stroke >= 14) {
      ctx.save();
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 5]);
      ctx.strokeStyle = "#fff";
      ctx.beginPath();
      ctx.moveTo(vertices[0], vertices[1]);
      for (let i = 3; i < count * 6; i += 6) ctx.lineTo(vertices[i], vertices[i + 1]);
      ctx.stroke();
      ctx.restore();
    }
  }
}

// One full-size live layer. A second stroke freezes only the occupied area
// of the first until its own backend response arrives.
export class TraceCanvas {
  private ctx?: CanvasRenderingContext2D;
  private mask?: SurfaceGuide;
  private grid?: SurfaceGuide["grid"];
  private plain?: PlainTrace;
  private dirty?: Rect;
  private timer?: ReturnType<typeof setTimeout>;
  private readonly point = new Vector3();
  private readonly frozen = new Map<Guide["points"], HTMLCanvasElement>();
  private readonly superseded = new WeakSet<Guide["points"]>();
  private readonly singleLayer = new WeakSet<Guide["points"]>();
  private readonly clip = new Matrix4();
  private hidden?: Set<number>;
  private last?: {
    points: Guide["points"];
    count: number;
    radius: number;
    resuming: boolean;
    tree: Mesh["geometry"]["boundsTree"];
    shells: ReturnType<typeof brushShells.get>;
  };

  constructor(
    private parent: HTMLElement,
    private tip: SVGSVGElement,
    private width: number,
    private height: number,
    private scale: number,
    private quality: Quality,
    private refresh: () => void
  ) {}

  private context() {
    clearTimeout(this.timer);
    if (this.ctx) return this.ctx;
    const layer = document.createElement("canvas");
    layer.setAttribute("aria-hidden", "true");
    layer.style.cssText = "position:absolute;inset:0;width:100%;height:100%;pointer-events:none";
    this.ctx = layer.getContext("2d") ?? undefined;
    if (this.ctx) this.parent.insertBefore(layer, this.tip);
    return this.ctx;
  }

  private prepareLayer(ctx: CanvasRenderingContext2D, stroke: number) {
    const { width, height } = this;
    const dpr = Math.min(this.scale, stroke > 16 ? 1.25 : 2);
    const w = Math.round(width * dpr),
      h = Math.round(height * dpr);
    if (ctx.canvas.width !== w || ctx.canvas.height !== h) {
      ctx.canvas.width = w;
      ctx.canvas.height = h;
      ctx.setTransform(w / width, 0, 0, h / height, 0, 0);
    } else if (this.dirty) ctx.clearRect(...this.dirty);
    ctx.canvas.style.visibility = "visible";
  }

  private area(live: Guide, stroke: number, start: number): Rect {
    const pad = Math.ceil(stroke / 2) + 2;
    const [x, y, w, h] = start && this.dirty ? this.dirty : [this.width, this.height, -this.width, -this.height];
    let left = x,
      right = x + w,
      top = y,
      bottom = y + h;
    for (let i = start; i < live.points.length; i++) {
      const { x: px, y: py } = projectGuidePoint(
        this.point.fromArray(live.points[i].point),
        this.clip,
        this.width,
        this.height
      );
      left = Math.min(left, px - pad);
      right = Math.max(right, px + pad);
      top = Math.min(top, py - pad);
      bottom = Math.max(bottom, py + pad);
    }
    return [left, top, right - left, bottom - top];
  }

  private freeze(points: Guide["points"]) {
    if (!this.ctx || !this.dirty) return false;
    const [x, y, w, h] = this.dirty,
      src = this.ctx.canvas;
    const left = Math.max(0, x),
      top = Math.max(0, y);
    const width = Math.min(this.width, x + w) - left,
      height = Math.min(this.height, y + h) - top;
    if (width <= 0 || height <= 0) return false;
    const layer = document.createElement("canvas");
    // Cap all pending bitmaps together at about 4 MiB for a rapid series.
    const limit = 512_000 / (1 + this.frozen.size) ** 2;
    const sx = src.width / this.width,
      sy = src.height / this.height;
    const scale = Math.min(sx, Math.sqrt(limit / (width * height)));
    layer.width = Math.ceil(width * scale);
    layer.height = Math.ceil(height * scale);
    layer.style.cssText = `position:absolute;left:${left}px;top:${top}px;width:${width}px;height:${height}px;pointer-events:none;opacity:${src.style.opacity}`;
    layer.setAttribute("aria-hidden", "true");
    const copy = layer.getContext("2d");
    if (!copy) return false;
    copy.drawImage(src, left * sx, top * sy, width * sx, height * sy, 0, 0, layer.width, layer.height);
    this.parent.insertBefore(layer, src);
    this.frozen.set(points, layer);
    return true;
  }

  update(
    preview: Guide | null,
    pending: Waiting | null,
    model: Mesh,
    clip: Matrix4,
    pixels: number,
    ortho: boolean
  ) {
    if (!preview && !pending?.size && !this.last && !this.frozen.size) return;
    const { hiddenSegments, meshData } = useAppStore.getState();
    const cameraChanged = !this.clip.equals(clip) || this.hidden !== hiddenSegments;
    if (cameraChanged) {
      // A pending screen snapshot is valid in exactly one view. Show the
      // actual mesh update after orbit/hide instead of painting through it.
      if (this.hidden && pending) for (const points of pending.keys()) this.superseded.add(points);
      this.clip.copy(clip);
      this.hidden = hiddenSegments;
      this.last = undefined;
      this.mask = undefined;
    }
    for (const [key, layer] of this.frozen) {
      if (!cameraChanged && pending?.has(key)) continue;
      layer.remove();
      this.frozen.delete(key);
    }
    let live: Guide | undefined;
    if (pending)
      for (const job of pending.values()) {
        if (!this.superseded.has(job.points)) live = job;
      }
    if (preview?.points.length) live = preview;
    if (pending?.size && live && !this.singleLayer.has(live.points)) {
      for (const job of pending.values()) {
        if (
          live.points === job.points ||
          this.frozen.has(job.points) ||
          this.superseded.has(job.points) ||
          !job.points.length
        )
          continue;
        // A very quick gesture can end between two animation frames.
        if (this.last?.points !== job.points || this.last.count !== job.points.length) {
          this.draw(job, pixels, model, false, meshData?.segmentLabels);
        }
        const copied = this.freeze(job.points);
        this.last = undefined;
        this.mask = undefined;
        if (!copied) {
          // Retrying every frame would restart the live stroke's depth pass.
          this.singleLayer.add(live.points);
          break;
        }
      }
    }
    if (live?.points.length && !this.frozen.has(live.points)) {
      this.draw(live, pixels, model, ortho, meshData?.segmentLabels);
    } else if (this.ctx && this.ctx.canvas.style.visibility !== "hidden") {
      this.ctx.canvas.style.visibility = "hidden";
      this.last = undefined;
      this.mask = undefined;
      this.timer = setTimeout(() => this.clearLayer(), 800);
    }
  }

  private draw(live: Guide, pixels: number, model: Mesh, ortho: boolean, labels?: ArrayLike<number>) {
    const { width, height, last, clip } = this;
    const geo = model.geometry,
      tree = geo.boundsTree,
      shells = brushShells.get(geo);
    // A previous commit can replace the render buffers without moving this
    // stroke. Keep its last surface sample until the new pick tree is ready.
    if (
      (!tree || !shells) &&
      last?.points === live.points &&
      last.count === live.points.length &&
      last.radius === live.radius &&
      !last.resuming &&
      this.mask
    )
      return;
    const reset =
      !last ||
      tree !== last.tree ||
      shells !== last.shells ||
      live.points !== last.points ||
      last.radius !== live.radius ||
      last.count > live.points.length;
    const changed = reset || last.count !== live.points.length;
    if (!changed && !last.resuming) return;
    // Acquire the layer before a surface sampler can retain the mesh.
    const ctx = this.context();
    if (!ctx) return;
    const fine = this.quality === "high";
    const stroke = gradientGuideAppearance(live, pixels).linewidth;
    if (reset) {
      this.mask = undefined;
      if (ortho && tree && shells && labels && stroke >= 14 && this.quality !== "economy") {
        const step = Math.max(1.5, stroke / (fine ? 44 : 30), Math.sqrt((width * height) / 160_000));
        const pick = visibleSurface(tree, geo, this.hidden!, labels);
        const shell = shells.length ? (id: number) => shells[originalFace(geo, id)] : undefined;
        this.mask = new SurfaceGuide(width, height, step, clip.clone(), pick, shell, this.grid);
        this.grid = this.mask.grid;
      }
    }
    // Sampling may span frames. Keep the previous trace while nothing changed.
    const resuming =
      !!this.mask && !this.mask.extend(live.points, live.radius, pixels, performance.now() + (fine ? 5 : 3));
    if (resuming) this.refresh();
    if (resuming && !changed) return;
    this.prepareLayer(ctx, stroke);
    this.dirty = this.area(live, stroke, reset ? 0 : last.count);
    if (!resuming && this.mask?.draw(ctx, live.stops, this.dirty)) {
      ctx.canvas.style.opacity = ".61";
    } else {
      ctx.canvas.style.opacity = String(0.31 + 0.46 / (1 + stroke / 12));
      this.plain ??= new PlainTrace();
      this.plain.draw(ctx, live, clip, width, height, stroke);
    }
    this.last = { points: live.points, count: live.points.length, radius: live.radius, resuming, tree, shells };
  }

  private clearLayer() {
    this.ctx?.canvas.remove();
    this.ctx = undefined;
    this.last = undefined;
    this.mask = undefined;
    this.grid = undefined;
    this.plain = undefined;
    this.dirty = undefined;
  }

  dispose() {
    clearTimeout(this.timer);
    this.clearLayer();
    for (const layer of this.frozen.values()) layer.remove();
    this.frozen.clear();
  }
}
