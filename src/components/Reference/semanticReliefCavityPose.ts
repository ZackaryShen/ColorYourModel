import type { Point } from "./referenceGeometry";
import type { CavityMesh, CavityWallFaces } from "./semanticReliefCavity";

type V3 = readonly [number, number, number];
type Mesh = Pick<CavityMesh, "vertices" | "faces">;
type Photo = Pick<ImageData, "data" | "width" | "height">;
type Pose = { yaw: number; pitch: number; distance: number; shift: number };
type Scored = { pose: Pose; iou: number };
interface Outline {
  width: number;
  height: number;
  left: Int32Array;
  right: Int32Array;
  x0: number;
  x1: number;
  y0: number;
  y1: number;
}

export type CavityPhotoHost = { point: Point } | { color: string } | "detect";

interface ProjectedLid {
  points: V3[];
  triangles: { id: number; indices: readonly [number, number, number] }[];
  extent: number;
  extremes: V3[];
}

const degrees = Math.PI / 180;
const scalar = (f: V3, x: number, y: number, z: number) => f[0] * x + f[1] * y + f[2] * z;

function hue(r: number, g: number, b: number) {
  const max = Math.max(r, g, b), min = Math.min(r, g, b), delta = max - min;
  if (!delta) return 0;
  const angle = max === r ? (g - b) / delta : max === g ? (b - r) / delta + 2 : (r - g) / delta + 4;
  return ((angle + 6) % 6) * 60;
}

function hueDistance(a: number, b: number) {
  return Math.abs(((a - b + 540) % 360) - 180);
}

function sampledHue(photo: Photo, x0: number, y0: number) {
  const { width, height, data } = photo;
  const nearby: number[] = [];
  for (let dy = -3; dy <= 3; dy++) for (let dx = -3; dx <= 3; dx++) {
    const x = x0 + dx, y = y0 + dy;
    if (x < 0 || y < 0 || x >= width || y >= height) continue;
    const i = (y * width + x) * 4;
    const r = data[i], g = data[i + 1], b = data[i + 2];
    if (data[i + 3] >= 192 && Math.max(r, g, b) >= 48 && Math.max(r, g, b) - Math.min(r, g, b) > 36) nearby.push(hue(r, g, b));
  }
  if (nearby.length < 16) return null;
  return nearby.reduce((seed, value) =>
    nearby.reduce((s, v) => s + hueDistance(v, value), 0) < nearby.reduce((s, v) => s + hueDistance(v, seed), 0) ? value : seed);
}

function materialHue(color: string) {
  if (!/^#[0-9a-f]{6}$/i.test(color)) return null;
  const value = Number.parseInt(color.slice(1), 16);
  const r = value >> 16, g = (value >> 8) & 255, b = value & 255;
  return Math.max(r, g, b) - Math.min(r, g, b) > 36 ? hue(r, g, b) : null;
}

function dominantMaterialHues(photo: Photo) {
  const votes = new Uint32Array(30);
  const { data, width, height } = photo;
  for (let y = 0; y < height; y += 4) for (let x = 0; x < width; x += 4) {
    const i = (y * width + x) * 4;
    const r = data[i], g = data[i + 1], b = data[i + 2];
    const value = Math.max(r, g, b);
    if (data[i + 3] < 192 || value <= 64 || value - Math.min(r, g, b) <= .33 * value) continue;
    votes[Math.floor(hue(r, g, b) / 12)]++;
  }
  const peaks = Array.from(votes, (count, i) => ({
    hue: 12 * i + 6, count: count + votes[(i + 29) % 30] + votes[(i + 1) % 30],
  })).filter(peak => peak.count > 0).sort((a, b) => b.count - a.count);
  const hues: number[] = [];
  for (const peak of peaks) {
    if (hues.every(value => hueDistance(value, peak.hue) >= 48)) hues.push(peak.hue);
    if (hues.length === 3) break;
  }
  return hues;
}

/** Either hint identifies the host hue. Pose and fold still come from this photo. */
function sourceOutline(photo: Photo, host: Exclude<CavityPhotoHost, "detect"> | { hue: number }): Outline | null {
  const { width: originalW, height: originalH, data } = photo;
  const scale = Math.min(1, 220 / Math.max(originalW, originalH));
  const width = Math.round(originalW * scale), height = Math.round(originalH * scale);
  const anchor = "point" in host && host.point.every(value => value >= 0 && value <= 1)
    ? [Math.round(host.point[0] * (originalW - 1)), Math.round(host.point[1] * (originalH - 1))] : null;
  const hostHue = "hue" in host ? host.hue : "color" in host ? materialHue(host.color) :
    anchor ? sampledHue(photo, anchor[0], anchor[1]) : null;
  if (hostHue === null) return null;
  const primary = new Uint8Array(width * height);
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const source = (Math.floor(y * originalH / height) * originalW + Math.floor(x * originalW / width)) * 4;
    const r = data[source], g = data[source + 1], b = data[source + 2];
    const value = Math.max(r, g, b), delta = value - Math.min(r, g, b);
    primary[y * width + x] = Number(data[source + 3] >= 192 && value > 64 && delta / value > .33 && hueDistance(hostHue, hue(r, g, b)) < 24);
  }
  const labels = new Int32Array(primary.length).fill(-1), queue = new Uint32Array(primary.length);
  const radius2 = (Math.min(width, height) * .025) ** 2;
  const cx = (anchor?.[0] ?? 0) * scale, cy = (anchor?.[1] ?? 0) * scale;
  let best: { index: number; count: number } | null = null;
  for (let i = 0; i < primary.length; i++) {
    if (!primary[i] || labels[i] !== -1) continue;
    let tail = 1, touchesAnchor = !anchor;
    queue[0] = i;
    labels[i] = i;
    const visit = (n: number) => {
      if (!primary[n] || labels[n] !== -1) return;
      labels[n] = i;
      queue[tail++] = n;
    };
    for (let j = 0; j < tail; j++) {
      const p = queue[j], x = p % width, y = Math.floor(p / width);
      touchesAnchor ||= (x - cx) ** 2 + (y - cy) ** 2 <= radius2;
      if (x > 0) visit(p - 1);
      if (x < width - 1) visit(p + 1);
      if (y > 0) visit(p - width);
      if (y < height - 1) visit(p + width);
    }
    if (touchesAnchor && (!best || tail > best.count)) best = { index: i, count: tail };
  }
  if (!best || best.count < .012 * width * height) return null;
  let x0 = width, x1 = 0, y0 = height, y1 = 0;
  const left = new Int32Array(height).fill(width), right = new Int32Array(height).fill(-1);
  for (let i = 0; i < labels.length; i++) {
    if (labels[i] !== best.index) continue;
    const x = i % width, y = Math.floor(i / width);
    left[y] = Math.min(left[y], x);
    right[y] = Math.max(right[y], x);
    x0 = Math.min(x0, x); x1 = Math.max(x1, x);
    y0 = Math.min(y0, y); y1 = Math.max(y1, y);
  }
  if (x1 - x0 < .18 * width || y1 - y0 < .05 * height || y1 - y0 > .48 * height) return null;
  return { width, height, left, right, x0, x1, y0, y1 };
}

function lidGeometry(mesh: Mesh, ownerFaces: readonly number[], axes: CavityWallFaces["axes"]): ProjectedLid | null {
  const ids = new Map<number, number>();
  const points: V3[] = [];
  const triangles: ProjectedLid["triangles"] = [];
  for (const id of ownerFaces) {
    if (!Number.isInteger(id) || id < 0 || id * 3 + 2 >= mesh.faces.length) return null;
    const ts: [number, number, number] = [0, 0, 0];
    for (let i = 0; i < 3; i++) {
      const vertex = mesh.faces[id * 3 + i];
      let mapped = ids.get(vertex);
      if (mapped === undefined) {
        const x = mesh.vertices[3 * vertex], y = mesh.vertices[3 * vertex + 1], z = mesh.vertices[3 * vertex + 2];
        if (![x, y, z].every(Number.isFinite)) return null;
        mapped = points.length;
        ids.set(vertex, mapped);
        points.push([scalar(axes.lateral, x, y, z), scalar(axes.inward, x, y, z), scalar(axes.up, x, y, z)]);
      }
      ts[i] = mapped;
    }
    triangles.push({ id, indices: ts });
  }
  if (!points.length) return null;
  const min = [Infinity, Infinity, Infinity], max = [-Infinity, -Infinity, -Infinity];
  for (const p of points) for (let i = 0; i < 3; i++) {
    min[i] = Math.min(min[i], p[i]); max[i] = Math.max(max[i], p[i]);
  }
  const center = min.map((value, i) => (value + max[i]) / 2);
  const local: V3[] = points.map(point => [point[0] - center[0], point[1] - center[1], point[2] - center[2]]);
  const extent = Math.max(...max.map((value, i) => value - min[i]));
  if (!extent) return null;
  const hull = new Set<V3>();
  // Retain support vertices over the sphere so coarse fitting does not need to sort the entire mesh.
  for (let az = 0; az < 360; az += 15) for (let el = -90; el <= 90; el += 15) {
    const azimuth = az * degrees, pitch = el * degrees;
    const dx = Math.cos(azimuth) * Math.cos(pitch), dy = Math.sin(azimuth) * Math.cos(pitch), dz = Math.sin(pitch);
    let best = -Infinity, winner = local[0];
    for (const point of local) {
      const support = dx * point[0] + dy * point[1] + dz * point[2];
      if (support <= best) continue;
      best = support; winner = point;
    }
    hull.add(winner);
  }
  return { points: local, triangles, extent, extremes: [...hull] };
}

function project(points: readonly V3[], pose: Pose) {
  const yaw = pose.yaw * degrees, pitch = pose.pitch * degrees;
  const c = Math.cos(yaw), s = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
  return points.map(([x,y,z]): V3 => {
    const forward = x * s + y * c;
    const inverse = 1 / (pose.distance - forward * cp - z * sp);
    return [(x * c - y * s) * inverse, (forward * sp - z * cp) * inverse, inverse];
  });
}

function alignment(points: readonly V3[], pose: Pose, outline: Outline) {
  let left = Infinity, right = -Infinity, top = Infinity;
  for (const [x, y] of points) { left = Math.min(left, x); right = Math.max(right, x); top = Math.min(top, y); }
  const scale = (outline.x1 - outline.x0) / (right - left);
  return { scale, dx: outline.x0 - left * scale, dy: outline.y0 - top * scale + pose.shift * outline.height };
}

function convexOutline(points: Point[]) {
  const sorted = points.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const cross = (a: Point, b: Point, c: Point) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
  const half = (order: Point[]) => {
    const out: Point[] = [];
    for (const point of order) {
      while (out.length > 1 && cross(out[out.length - 2], out[out.length - 1], point) <= 0) out.pop();
      out.push(point);
    }
    return out.slice(0, -1);
  };
  return [...half(sorted), ...half(sorted.reverse())];
}

function outlineScore(mesh: ProjectedLid, pose: Pose, source: Outline) {
  const basis = project(mesh.extremes, pose);
  const { scale, dx, dy } = alignment(basis, pose, source);
  const bounds = convexOutline(basis.map(([x, y]) => [x * scale + dx, y * scale + dy]));
  let intersection = 0, union = 0;
  // A foreground host or lip may cover the bottom of the lid in the actual photo.
  const limit = source.y0 + .82 * (source.y1 - source.y0);
  for (let row = Math.max(0, source.y0 - 10); row <= limit; row++) {
    let l = Infinity, r = -Infinity;
    for (let i = 0; i < bounds.length; i++) {
      const [ax, ay] = bounds[i], [bx, by] = bounds[(i + 1) % bounds.length];
      const sample = row + .5;
      if (sample < Math.min(ay, by) || sample >= Math.max(ay, by)) continue;
      const point = ax + (bx - ax) * (sample - ay) / (by - ay);
      l = Math.min(l, point); r = Math.max(r, point);
    }
    const a = Math.max(0, r - l), b = Math.max(0, source.right[row] - source.left[row] + 1);
    const common = Math.max(0, Math.min(r, source.right[row] + 1) - Math.max(l, source.left[row]));
    intersection += common;
    union += a + b - common;
  }
  return union ? intersection / union : 0;
}

function restoreFit(mesh: ProjectedLid, outline: Outline) {
  const bands: Record<"left" | "right" | "frontal", Scored[]> = { left: [], right: [], frontal: [] };
  const trial = (pose: Pose) => {
    const iou = outlineScore(mesh, pose, outline);
    const bucket = pose.yaw > 8 ? bands.left : pose.yaw < -8 ? bands.right : bands.frontal;
    bucket.push({ pose, iou });
  };
  for (let yaw = -60; yaw <= 60; yaw += 10) for (let pitch = 5; pitch <= 48; pitch += 7) {
    for (const range of [1.4, 2.5, 5]) for (const shift of [-.02, 0, .02]) {
      trial({ yaw, pitch, distance: mesh.extent * range, shift });
    }
  }
  const ranked = (values: Scored[]) => values.sort((a, b) => b.iou - a.iou);
  for (const choices of Object.values(bands)) {
    const shortlist = ranked(choices).slice(0, 3);
    for (const { pose } of shortlist) for (const yaw of [-6, -3, 0, 3, 6]) for (const tilt of [-4, 0, 4]) {
      if (pose.pitch + tilt <= 0) continue;
      trial({ ...pose, yaw: pose.yaw + yaw, pitch: pose.pitch + tilt });
    }
  }
  const best = ranked(Object.values(bands).flat())[0];
  const competing = ranked(best.pose.yaw < -8 ? [...bands.left, ...bands.frontal] : [...bands.right, ...bands.frontal])[0];
  return { ...best, margin: best.iou - competing.iou };
}

function sideProjection(mesh: ProjectedLid, fit: Pose, outline: Outline, width: number, height: number,
  faceIds: readonly number[]) {
  const anchor = alignment(project(mesh.extremes, fit), fit, outline);
  const projectAll = project(mesh.points, fit).map(([x, y, depth]) => [
    (x * anchor.scale + anchor.dx) * width / outline.width,
    (y * anchor.scale + anchor.dy) * height / outline.height, depth,
  ]);
  const selected = new Set(faceIds);
  const nearest = new Float32Array(width * height);
  const mask = new Uint8Array(width * height);
  for (const { id, indices: [a, b, c] } of mesh.triangles) {
    const [ax, ay, ad] = projectAll[a], [bx, by, bd] = projectAll[b], [cx, cy, cd] = projectAll[c];
    const area = (bx - ax) * (cy - ay) - (cx - ax) * (by - ay);
    if (Math.abs(area) < 1e-5) continue;
    const l = Math.max(0, Math.floor(Math.min(ax, bx, cx))), t = Math.max(0, Math.floor(Math.min(ay, by, cy)));
    const r = Math.min(width - 1, Math.ceil(Math.max(ax, bx, cx))), d = Math.min(height - 1, Math.ceil(Math.max(ay, by, cy)));
    const match = selected.has(id) ? 1 : 0;
    for (let y = t; y <= d; y++) for (let x = l; x <= r; x++) {
      const vx = x + .5 - ax, vy = y + .5 - ay;
      const bu = (vx * (cy - ay) - vy * (cx - ax)) / area;
      const cu = ((bx - ax) * vy - (by - ay) * vx) / area;
      if (bu < 0 || cu < 0 || bu + cu > 1) continue;
      const depth = ad + bu * (bd - ad) + cu * (cd - ad), i = y * width + x;
      if (depth <= nearest[i]) continue;
      nearest[i] = depth;
      mask[i] = match;
    }
  }
  return mask;
}

/** Fit the host outline and project a physical side through the fitted photo camera. */
export function registerCavitySidePhoto(photo: Photo, mesh: Mesh, ownerFaces: readonly number[],
  walls: CavityWallFaces, host: CavityPhotoHost, side: "left" | "right") {
  if (photo.width < 120 || photo.height < 120 || photo.data.length !== 4 * photo.width * photo.height) return null;
  const shape = lidGeometry(mesh, ownerFaces, walls.axes);
  if (!shape) return null;
  const hints = host === "detect" ? dominantMaterialHues(photo).map(hue => ({ hue })) : [host];
  const registered = [];
  for (const hint of hints) {
    const outline = sourceOutline(photo, hint);
    if (!outline) continue;
    const fit = restoreFit(shape, outline);
    const matchingSide = side === "right" ? fit.pose.yaw < -8 : fit.pose.yaw > 8;
    if (matchingSide && fit.iou >= .88 && fit.margin >= .015) registered.push({ fit, outline });
  }
  if (registered.length !== 1) return null;
  const [{ outline, fit }] = registered;
  return { fit, mask: sideProjection(shape, fit.pose, outline, photo.width, photo.height, walls[side]) };
}


/** Front-facing source visibility is checked before comparing to the authored photo. */
export function registerCavityRearPhoto(photo: Photo, mesh: Mesh, ownerFaces: readonly number[],
  walls: CavityWallFaces, hostPoint: Point) {
  const outline = sourceOutline(photo, { point: hostPoint });
  const shape = outline && lidGeometry(mesh, ownerFaces, walls.axes);
  if (!outline || !shape) return null;
  const fit = restoreFit(shape, outline);
  if (Math.abs(fit.pose.yaw) > 12 || fit.iou < .88) return null;
  return sideProjection(shape, fit.pose, outline, photo.width, photo.height, walls.rear);
}
