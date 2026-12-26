import { Matrix4, Ray, Vector3 } from "three";
import type { GradientColor } from "../../utils/gradientPaint";
import type { GradientHit } from "./gradientGesture";
import { TraceReach } from "./traceReach";

// Project in CSS pixels. Preserve clip depth for the surface mask.
export function projectGuidePoint(point: Vector3, clip: Matrix4, width: number, height: number) {
  point.applyMatrix4(clip);
  return point.set(((1 + point.x) * width) / 2, ((1 - point.y) * height) / 2, point.z);
}

// Storage for one live trace. Never retain scene data or the picking callback
// in the cache, since either can keep a replaced mesh alive.
class SurfaceGrid {
  readonly depths: Float32Array;
  readonly shells?: Uint32Array;
  readonly reach: TraceReach;
  readonly distance: Float64Array;
  readonly along: Float32Array;
  readonly touched: Uint32Array;
  readonly rgba: Uint8ClampedArray<ArrayBuffer>;
  texture?: CanvasRenderingContext2D;
  image?: ImageData;

  constructor(readonly cols: number, readonly rows: number, withShells: boolean) {
    const count = cols * rows;
    this.rgba = new Uint8ClampedArray(count * 4);
    this.depths = new Float32Array(count).fill(NaN);
    if (withShells) this.shells = new Uint32Array(count);
    this.reach = new TraceReach(cols, this.depths, this.shells);
    this.distance = new Float64Array(count).fill(Infinity);
    this.along = new Float32Array(count);
    this.touched = new Uint32Array(count);
  }

  reset() {
    this.depths.fill(NaN);
    this.distance.fill(Infinity);
    this.rgba.fill(0);
    this.shells?.fill(0);
    this.reach.reset();
    // Along and touched are write-before-read with a per-gesture count.
  }
}

// Orthographic preview. Only new cells in the swept footprint cast rays.
export class SurfaceGuide {
  readonly cols: number;
  readonly rows: number;
  readonly grid: SurfaceGrid;
  private total = 0;
  private used = 0;
  private readonly ray = new Ray();
  private readonly inverse: Matrix4;
  private readonly gridX: Vector3;
  private readonly gridY: Vector3;
  private readonly contacts = new Map<number, number>();
  private readonly depthScale: number;
  private readonly a = new Vector3();
  private readonly b = new Vector3();
  private processed = 0;
  private nextCell = 0;

  constructor(
    readonly width: number,
    readonly height: number,
    private readonly step: number,
    readonly clip: Matrix4,
    private readonly pick: (
      ray: Ray
    ) => { point: Vector3; faceIndex?: number | null; face?: { normal: Vector3 } | null } | undefined,
    private readonly shell?: (face: number) => number,
    reuse?: SurfaceGrid
  ) {
    this.cols = Math.ceil(width / step);
    this.rows = Math.ceil(height / step);
    if (reuse && this.cols === reuse.cols && this.rows === reuse.rows && !!shell === !!reuse.shells) {
      this.grid = reuse;
      reuse.reset();
    } else {
      this.grid = new SurfaceGrid(this.cols, this.rows, !!shell);
    }
    this.inverse = clip.clone().invert();
    this.gridX = new Vector3().setFromMatrixColumn(this.inverse, 0).multiplyScalar((2 * step) / width);
    this.gridY = new Vector3().setFromMatrixColumn(this.inverse, 1).multiplyScalar((-2 * step) / height);
    const m = clip.elements;
    this.depthScale = 1 / Math.hypot(m[2], m[6], m[10]);
  }

  private depth(x: number, y: number, index: number) {
    const { depths, reach, shells } = this.grid;
    if (!Number.isNaN(depths[index])) return depths[index];
    const nx = (x * 2) / this.width - 1,
      ny = 1 - (y * 2) / this.height;
    const { origin, direction } = this.ray;
    origin.set(nx, ny, -1).applyMatrix4(this.inverse);
    direction.set(nx, ny, 1).applyMatrix4(this.inverse).sub(origin).normalize();
    const hit = this.pick(this.ray);
    depths[index] = hit ? origin.distanceTo(hit.point) : Infinity;
    const normal = hit?.face?.normal;
    if (normal) {
      const facing = -normal.dot(direction);
      // Shallow slopes already fit the depth tolerance of two cells.
      if (Math.abs(facing) < 0.5 && Math.abs(facing) > 1e-6)
        reach.slope(index, normal.dot(this.gridX) / facing, normal.dot(this.gridY) / facing);
    }
    if (shells && this.shell && hit?.faceIndex != null) shells[index] = this.shell(hit.faceIndex);
    return depths[index];
  }

  private project(point: GradientHit, v: Vector3, px: number) {
    projectGuidePoint(v.fromArray(point.point), this.clip, this.width, this.height);
    v.z = (1 + v.z) * this.depthScale * px;
  }

  private anchor(p: Vector3, px: number, shell: number | undefined, limit: number, along: number) {
    const x = p.x / this.step,
      y = p.y / this.step;
    if (this.grid.reach.seed(x, y, p.z / px, shell, limit)) return;
    // Real cursor hits can fall between all grid rays on a wire or antenna.
    // Keep one coloured contact without seeding another surface through it.
    if (x < 0 || y < 0 || x >= this.cols || y >= this.rows) return;
    const id = Math.floor(y) * this.cols + Math.floor(x);
    // The cell's centre ray may have hit a panel behind the wire. This
    // mark belongs to the cursor only and never joins the panel's grid.
    if (!this.grid.reach.coverage(id) && !this.contacts.has(id)) this.contacts.set(id, along);
  }

  extend(points: GradientHit[], radius: number, px: number, deadline: number) {
    const { depths, shells, distance, touched, along, reach } = this.grid;
    const { a, b, step, cols, rows } = this;
    const r = radius * px;
    const outer = r + step / 2;
    // Accommodate sloping surfaces. Reject depth jumps across close folds.
    const limit = Math.max(step * 2, r / 4) / px;
    let cells = 0;
    // A press is a zero-length span. A drag already has its first cap.
    if (this.processed === 0 && points.length > 1 && !this.nextCell) this.processed = 1;
    for (; this.processed < points.length; this.processed++) {
      const start = points[Math.max(0, this.processed - 1)];
      this.project(start, a, px);
      this.project(points[this.processed], b, px);
      const from = this.shell?.(start.faceId);
      const to = this.shell?.(points[this.processed].faceId);
      const x0 = Math.max(0, Math.floor((Math.min(a.x, b.x) - outer) / step));
      const y0 = Math.max(0, Math.floor((Math.min(a.y, b.y) - outer) / step));
      const x1 = Math.min(cols, Math.ceil((Math.max(a.x, b.x) + outer) / step));
      const y1 = Math.min(rows, Math.ceil((Math.max(a.y, b.y) + outer) / step));
      const dx = b.x - a.x,
        dy = b.y - a.y,
        dz = b.z - a.z;
      const projected = dx * dx + dy * dy,
        len = projected + dz * dz,
        length = Math.sqrt(len);
      const width = Math.max(0, x1 - x0);
      for (let n = this.nextCell; n < width * (y1 - y0); n++) {
        if ((cells++ & 31) === 0 && performance.now() > deadline) {
          this.nextCell = n;
          return false;
        }
        const i = x0 + (n % width),
          j = y0 + Math.floor(n / width);
        const index = j * cols + i;
        const x = (i + 0.5) * step,
          y = (j + 0.5) * step;
        const u = x - a.x,
          v = y - a.y;
        // Screen distance is a lower bound on the distance to the 3D span.
        if (Number.isNaN(depths[index])) {
          const s = projected > 0 ? Math.max(0, Math.min(1, (u * dx + v * dy) / projected)) : 0;
          if ((u - s * dx) ** 2 + (v - s * dy) ** 2 > outer * outer) continue;
        }
        const z = this.depth(x, y, index) * px;
        if (!Number.isFinite(z)) continue;
        if (shells && shells[index] !== from && shells[index] !== to) continue;
        const w = z - a.z;
        const t = len > 0 ? Math.max(0, Math.min(1, (u * dx + v * dy + w * dz) / len)) : 0;
        const d2 = (u - t * dx) ** 2 + (v - t * dy) ** 2 + (w - t * dz) ** 2;
        // Preserve the earliest point for ties, including a retraced span.
        if (d2 >= outer * outer || d2 + 1e-10 >= distance[index]) continue;
        if (distance[index] === Infinity) touched[this.used++] = index;
        distance[index] = d2;
        along[index] = this.total + t * length;
        reach.cover(index, (255 * (outer - Math.sqrt(d2))) / step, limit);
      }
      this.nextCell = 0;
      if (this.processed === 1) this.anchor(a, px, from, limit, this.total);
      this.total += length;
      this.anchor(b, px, to, limit, this.total);
    }
    return true;
  }

  coverage(x: number, y: number) {
    return this.grid.reach.coverage(Math.floor(y / this.step) * this.cols + Math.floor(x / this.step));
  }

  // Recolour only the swept cells when a longer stroke moves the stop positions.
  rasterize(stops: GradientColor[]) {
    const { rgba, touched, reach } = this.grid;
    const end = stops.length - 1;
    const scale = this.total > 0 ? end / this.total : 0;
    const color = (id: number, along: number, alpha: number) => {
      rgba[id * 4 + 3] = alpha;
      if (!alpha) return;
      const t = Math.min(end, along * scale);
      const stop = Math.min(end - 1, Math.floor(t));
      const a = stops[stop],
        b = stops[stop + 1],
        mix = t - stop;
      for (let k = 0; k < 3; k++) rgba[id * 4 + k] = a[k] + mix * (b[k] - a[k]);
    };
    for (let i = 0; i < this.used; i++) {
      const id = touched[i];
      color(id, this.grid.along[id], reach.coverage(id));
    }
    for (const [id, along] of this.contacts) {
      if (!reach.coverage(id)) color(id, along, 255);
    }
    return rgba;
  }

  draw(ctx: CanvasRenderingContext2D, stops: GradientColor[], dirty: [number, number, number, number]) {
    const { grid } = this;
    if (!grid.texture) {
      const layer = document.createElement("canvas");
      layer.width = this.cols;
      layer.height = this.rows;
      grid.texture = layer.getContext("2d") ?? undefined;
    }
    if (!grid.texture) return false;
    this.rasterize(stops);
    grid.image ??= new ImageData(grid.rgba, this.cols, this.rows);
    const [x, y, w, h] = dirty;
    grid.texture.putImageData(
      grid.image,
      0,
      0,
      Math.floor(x / this.step) - 1,
      Math.floor(y / this.step) - 1,
      Math.ceil(w / this.step) + 3,
      Math.ceil(h / this.step) + 3
    );
    ctx.save();
    ctx.beginPath();
    ctx.rect(...dirty);
    ctx.clip();
    ctx.drawImage(grid.texture.canvas, 0, 0, this.cols * this.step, this.rows * this.step);
    ctx.restore();
    return true;
  }
}
