import { Box3, Vector3 } from "three";
import { Finish } from "./fairingFinish";

type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };
type Range = { firstFace: number; endFace: number };
type Frame = { front: Vector3; along: Vector3; up: Vector3; across: Vector3; radius: number };

// Use the assembled axle frame to distinguish loose hardware from body paint.
// Only transfer a pin's finish to matching recessed walls on BOTH body halves.
export function finishHardware(mesh: Mesh, ranges: Range[], sides: Range[], frame: Frame, labels: Uint8Array) {
  const { front, along, up, across, radius } = frame;
  const point = new Vector3();
  const local = new Vector3();
  function vertex(i: number) {
    point.fromArray(mesh.vertices, mesh.faces[i] * 3).sub(front);
    return local.set(point.dot(along), point.dot(across), point.dot(up)).divideScalar(radius);
  }
  const paint = (range: Range, finish: Finish) => {
    for (let f = range.firstFace; f < range.endFace; f++) if (labels[f]) labels[f] = finish + 1;
  };
  const pins = [];
  for (const range of ranges) {
    if (sides.includes(range)) continue;
    const { firstFace, endFace } = range;
    const box = new Box3();
    for (let i = 3 * firstFace; i < 3 * endFace; i++) box.expandByPoint(vertex(i));
    const center = box.getCenter(new Vector3());
    const size = box.getSize(new Vector3());
    const diameter = Math.max(size.x, size.z);
    // The separate, flat brake lever extends farther out than the thick rubber grip.
    if (center.z > 2 && Math.abs(center.y) > 0.8 && size.y > 2 * size.z && size.y > size.x && size.y < 1)
      paint(range, Finish.Metal);
    // Short locating dowels cross the split plane. Long axles and off-centre
    // pivots need their own finish, even when their section looks round.
    const shortDowel =
      diameter > 0 &&
      diameter < 0.25 &&
      size.y > 1.5 * diameter &&
      size.y < 3 * diameter &&
      Math.min(size.x, size.z) > 0.95 * diameter &&
      Math.abs(center.y) < diameter / 4;
    if (!shortDowel) continue;
    const sectors = new Set<number>();
    let round = true;
    for (let i = 3 * firstFace; i < 3 * endFace; i++) {
      const { x, z } = vertex(i).sub(center);
      const r = Math.hypot(x, z) / diameter;
      if (r > 0.53) {
        round = false;
        break;
      }
      if (r > 0.46) sectors.add(Math.round((Math.atan2(z, x) * 8) / Math.PI) & 15);
    }
    if (round && sectors.size >= 14) pins.push({ range, center, diameter, length: size.y });
  }
  // Bound the search on assemblies with many unrelated fasteners.
  if (pins.length > 12) return;
  for (const { range, center, diameter, length } of pins) {
    const sockets = sides.map(({ firstFace, endFace }) => {
      const walls = [];
      let side = 0;
      const sectors = new Set<number>();
      for (let f = firstFace; f < endFace; f++) {
        if (!labels[f]) continue;
        let fits = true,
          depth = 0;
        // Include the clearance and entry chamfer, reject triangles spanning
        // beyond the hole and coplanar faces at the split.
        for (let k = 0; k < 3; k++) {
          const { x, y, z } = vertex(3 * f + k).sub(center);
          if (Math.abs(y) > 0.65 * length || x * x + z * z > (0.72 * diameter) ** 2) {
            fits = false;
            break;
          }
          if (Math.abs(y) > Math.abs(depth)) depth = y;
        }
        if (!fits || Math.abs(depth) < 0.01 * length) continue;
        walls.push(f);
        if (Math.abs(depth) > 0.35 * length) {
          if (side && Math.sign(depth) !== side) return null;
          side = Math.sign(depth);
          const { x, z } = vertex(3 * f).sub(center);
          const r = Math.hypot(x, z) / diameter;
          if (r > 0.48 && r < 0.6) sectors.add(Math.round((Math.atan2(z, x) * 8) / Math.PI) & 15);
        }
      }
      return sectors.size >= 12 ? { walls, side } : null;
    });
    const [a, b] = sockets;
    if (sockets.length !== 2 || !a || !b || a.side === b.side) continue;
    paint(range, Finish.Metal);
    for (const { walls } of [a, b]) for (const f of walls) labels[f] = 1 + Finish.Metal;
  }
}

// Fit the boot axis in profile using triangle area, so dense corrugations
// don't skew its rake. Extend at most one diameter into the steering head.
export function refineJunctions(
  band: number[],
  parts: (string | undefined)[],
  labels: Uint8Array,
  scale: number,
  x: Float32Array,
  d: Float32Array,
  h: Float32Array,
  area: Float32Array,
) {
  let sum = 0,
    sx = 0,
    sh = 0,
    shh = 0,
    sxh = 0;
  let low = Infinity,
    high = -Infinity,
    inner = Infinity,
    outer = 0;
  let pivot = Infinity,
    near = Infinity,
    far = 0,
    seat = 0;
  for (const f of band) {
    if (parts[f] === "boot") {
      const w = area[f];
      sum += w;
      sx += w * x[f];
      sh += w * h[f];
      shh += w * h[f] * h[f];
      sxh += w * x[f] * h[f];
      low = Math.min(low, h[f]);
      high = Math.max(high, h[f]);
      inner = Math.min(inner, d[f]);
      outer = Math.max(outer, d[f]);
    } else if (parts[f] === "arm") {
      pivot = Math.min(pivot, x[f]);
      near = Math.min(near, d[f]);
      far = Math.max(far, d[f]);
    } else if (parts[f] === "saddle") seat = Math.max(seat, d[f]);
  }
  const diameter = outer - inner;
  const variance = sum * shh - sh * sh;
  const rake = variance > 0 ? (sum * sxh - sx * sh) / variance : 0;
  const fitted = diameter > 0.1 && diameter < 0.4 && high - low > 2 * diameter && rake > 0 && rake * scale < 0.7;
  const arm = pivot > 0.5 && pivot < 0.8 && near > 0.25 && far > near && far < 0.65;
  for (const f of band) {
    if (parts[f] || d[f] < 0.003) continue;
    if (labels[f] === Finish.Metal + 1) {
      if (fitted && h[f] > high - 0.1 * diameter && h[f] < high + diameter) {
        const axis = sx / sum + (h[f] - sh / sum) * rake;
        if (Math.hypot((x[f] - axis) * scale, d[f] - (inner + outer) / 2) < diameter * 0.53)
          labels[f] = Finish.Dark + 1;
      }
      // Rubber tread projects past the end of the footrest bracket.
      if (arm && d[f] > far + 0.13 && Math.hypot((x[f] - pivot) * scale + 0.17, h[f]) < 0.09)
        labels[f] = Finish.Dark + 1;
    } else if (labels[f] === Finish.Dark + 1 && arm && d[f] < near - 0.03) {
      // Only the inboard pivot boss, leaving the chain and outer wall alone.
      if (Math.hypot((x[f] - pivot) * scale - 0.015, h[f] - 0.21) < 0.14 && h[f] > 0.1) labels[f] = Finish.Metal + 1;
    } else if (labels[f] === Finish.Shell + 1) {
      if (seat > 0 && seat < 0.5 && d[f] < seat && x[f] > 0.55 && x[f] < 0.8 && h[f] > 1.45 && h[f] < 2.1)
        labels[f] = Finish.Dark + 1;
      // The shroud stay runs parallel to the fork, about two boot
      // diameters aft of its axis. Keep the outer painted lip intact.
      if (
        fitted &&
        d[f] > 0.42 &&
        d[f] < 0.67 &&
        h[f] > 0.95 &&
        h[f] < 1.8 &&
        Math.abs((x[f] - sx / sum - (h[f] - sh / sum) * rake) * scale - 1.85 * diameter) < diameter * 0.3
      )
        labels[f] = Finish.Metal + 1;
    }
  }
}
