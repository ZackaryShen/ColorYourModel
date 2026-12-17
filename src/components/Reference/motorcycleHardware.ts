import type { RearProfile } from "./motorcycleRear";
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

// Offsets and facing cutoffs calibrated on the SB-555V split body.
// Normals are in axle coordinates, mirrored outward on each half.
// Area-weight the boot axis so dense corrugations don't skew its rake.
export function refineJunctions(
  band: number[],
  parts: (string | undefined)[],
  labels: Uint8Array,
  scale: number,
  x: Float32Array,
  d: Float32Array,
  h: Float32Array,
  area: Float32Array,
  facing: Float32Array,
  rear: RearProfile | null = null,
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
  let pipeStart = Infinity,
    pipeEnd = -Infinity,
    tail = -Infinity,
    roof = -Infinity;
  let cylinderBack = -Infinity,
    bottom = Infinity,
    top = -Infinity,
    wall = 0;
  for (const f of band) {
    if (!labels[f] || !(area[f] > 0)) continue;
    if (x[f] > 1) {
      tail = Math.max(tail, x[f]);
      roof = Math.max(roof, h[f]);
    }
    if (parts[f] === "silencer") {
      pipeStart = Math.min(pipeStart, x[f]);
      pipeEnd = Math.max(pipeEnd, x[f]);
    } else if (parts[f] === "cylinder") {
      cylinderBack = Math.max(cylinderBack, x[f]);
      bottom = Math.min(bottom, h[f]);
      top = Math.max(top, h[f]);
      wall = Math.max(wall, d[f]);
    } else if (parts[f] === "boot") {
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
  // Split high-exhaust template only. X uses wheelbase, transverse and
  // vertical distances use wheel radii. Reject partial fits before extrapolating.
  const span = pipeEnd - pipeStart;
  const pipe = span * scale > 0.4 && span * scale < 1.6 && pipeEnd > 0.9;
  const cowl = pipe && tail > pipeEnd && (tail - pipeEnd) * scale < 1 && roof > 2 && roof < 2.7;
  const cylinder = top - bottom > 0.2 && wall > 0.15 && wall < 0.5 && cylinderBack < 0.65;
  // Measure just the trailing eighth: the full barrel tilts up and
  // would place the projected bore below its actual centre.
  let left = Infinity,
    right = -Infinity,
    floor = Infinity,
    ceiling = -Infinity;
  if (pipe)
    for (const f of band) {
      if (parts[f] !== "silencer" || !labels[f] || !(area[f] > 0) || x[f] < pipeEnd - span / 8) continue;
      left = Math.min(left, d[f]);
      right = Math.max(right, d[f]);
      floor = Math.min(floor, h[f]);
      ceiling = Math.max(ceiling, h[f]);
    }
  const width = right - left,
    rise = ceiling - floor;
  const outlet = width > 0.15 && width < 0.55 && Math.abs(width - rise) < width * 0.2;
  const boreDepth = (left + right) / 2,
    boreHeight = (floor + ceiling) / 2,
    barrel = (rise + width) / 2;
  const roofGap = roof - boreHeight;
  // The measured pair spacing must agree within 20% after projection.
  const aligned =
    cowl && outlet && rear && roofGap > 0 && Math.abs((rear.spacing * roofGap) / (2 * boreDepth) - 1) < 0.2
      ? rear
      : null;
  // The folded lamp sits in the top third of this cowl. Include half
  // the observed lamp height below its luminous face for the bevel.
  const lampTop = aligned ? aligned.start * roofGap : 0.09;
  const lampBottom = aligned ? Math.min(0.32, (aligned.end + (aligned.end - aligned.start) / 2) * roofGap) : 0.27;
  const { Dark, Shell, Metal, Trim } = Finish;
  for (const f of band) {
    if (!labels[f] || !(area[f] > 0) || d[f] < 0.003) continue;
    const along = facing[3 * f],
      out = facing[3 * f + 1],
      up = facing[3 * f + 2];
    if (parts[f] === "silencer" && pipe) {
      // Only the inward arc of the last third exposes the metal insert.
      const progress = (x[f] - pipeStart) / span;
      if (labels[f] === Metal + 1 && (progress < 0.6 || out > 0.55)) labels[f] = Dark + 1;
      else if (labels[f] === Dark + 1 && progress > 0.65 && out < 0.24) labels[f] = Metal + 1;
    }
    if (parts[f]) continue;
    if (outlet && labels[f] === Metal + 1 && x[f] > pipeEnd) {
      const extension = ((x[f] - pipeEnd) * scale) / barrel;
      const radial = Math.hypot(d[f] - boreDepth, h[f] - boreHeight) / barrel;
      // Rear-facing recessed plate inside the rim, and the narrow rubber
      // collar before it. Leave the protruding metal annulus intact.
      if (
        (extension < 0.25 && radial < 0.32 && along > 0.95) ||
        (extension < 0.125 && radial > 0.38 && radial < 0.54 && along > 0 && along < 0.4)
      )
        labels[f] = Dark + 1;
    }
    const offset = fitted ? ((x[f] - sx / sum - (h[f] - sh / sum) * rake) * scale) / diameter : Infinity;
    if (labels[f] === Metal + 1) {
      if (fitted && h[f] > high - 0.1 * diameter && h[f] < high + diameter) {
        const axis = sx / sum + (h[f] - sh / sum) * rake;
        if (Math.hypot((x[f] - axis) * scale, d[f] - (inner + outer) / 2) < diameter * 0.53) labels[f] = Dark + 1;
      }
      // Rubber tread projects past the end of the footrest bracket.
      if (arm && d[f] > far + 0.13 && Math.hypot((x[f] - pivot) * scale + 0.17, h[f]) < 0.09) labels[f] = Dark + 1;
    } else if (labels[f] === Dark + 1 && arm && d[f] < near - 0.03) {
      // Only the inboard pivot boss, leaving the chain and outer wall alone.
      if (Math.hypot((x[f] - pivot) * scale - 0.015, h[f] - 0.21) < 0.14 && h[f] > 0.1) labels[f] = Metal + 1;
    } else if (labels[f] === Shell + 1) {
      if (seat > 0 && seat < 0.5 && d[f] < seat && x[f] > 0.55 && x[f] < 0.8 && h[f] > 1.45 && h[f] < 2.1)
        labels[f] = Dark + 1;
      // The shroud stay runs parallel to the fork, about two boot
      // diameters aft of its axis. Keep the outer painted lip intact.
      if (fitted && d[f] > 0.42 && d[f] < 0.67 && h[f] > 0.95 && h[f] < 1.8 && Math.abs(offset - 1.85) < 0.3)
        labels[f] = Metal + 1;
    }

    // Where the stay meets the shroud, the flank rolls back to shell
    // colour while the exposed outer arc continues the metal support.
    if (Math.abs(offset - 1.85) < 0.5 && h[f] > 1 && h[f] < 1.8) {
      if (labels[f] === Metal + 1 && d[f] > 0.65 && Math.abs(along) > 0.76 && out < 0.57) labels[f] = Shell + 1;
      else if (labels[f] === Shell + 1 && d[f] > 0.72 && out > 0.72) labels[f] = Metal + 1;
    }
    if (fitted) {
      // The central plastic web crosses the steering stem. Its normal
      // follows the fork rake; adjacent machined flats do not.
      if (
        labels[f] === Metal + 1 &&
        d[f] < diameter / 2 &&
        h[f] > 1 &&
        h[f] < 1.55 &&
        offset > 1 &&
        offset < 2.8 &&
        Math.abs(along) > 0.3 &&
        Math.abs(up - along * rake * scale) < 0.08
      )
        labels[f] = Shell + 1;
      // Rubber grips sit outboard of the fork. Preserve the underside of the visor.
      if (labels[f] === Metal + 1 && x[f] > 0.32 && x[f] < 0.4 && h[f] > 2.43 && d[f] > outer) labels[f] = Dark + 1;
      if (
        labels[f] === Dark + 1 &&
        x[f] > 0.18 &&
        x[f] < 0.32 &&
        h[f] > 1.52 &&
        h[f] < 1.71 &&
        d[f] < 0.34 &&
        up < -0.7
      )
        labels[f] = Shell + 1;
    }
    if (cylinder) {
      // A forward normal alone includes the crankcase. Only darken the
      // downward recess behind the fins. The painted fold lies outside them.
      const aft = (x[f] - cylinderBack) * scale;
      if (
        labels[f] === Metal + 1 &&
        aft > -0.16 &&
        aft < 0.4 &&
        d[f] < wall &&
        h[f] > bottom - 0.15 &&
        h[f] < top &&
        along < -0.76 &&
        up < -0.3
      )
        labels[f] = Dark + 1;
      if (
        labels[f] === Shell + 1 &&
        aft > -0.85 &&
        aft < -0.12 &&
        d[f] > wall &&
        d[f] < wall + 0.09 &&
        h[f] > top - 0.07 &&
        h[f] < top + 0.13 &&
        out > -0.93 &&
        out < 0
      )
        labels[f] = Trim + 1;
    }
    if (cowl && (tail - x[f]) * scale < 0.68 && x[f] > 1) {
      // Measure from the roof to keep the lamp off the top lip and
      // separate the dark return below it from the pale outer shell.
      const below = roof - h[f];
      if (labels[f] === Trim + 1 && below < 0.036 && d[f] < 0.17) labels[f] = Shell + 1;
      const inset = (tail - x[f]) * scale;
      if (outlet && d[f] < 0.2) {
        // Exclude the pale lip above and the white crosspiece below the stop lamp.
        if (d[f] < 0.08 && below < 0.1 && labels[f] === Trim + 1) labels[f] = Shell + 1;
        if (d[f] < 0.15 && along > 0.45 && below < lampBottom && (aligned || labels[f] === Metal + 1)) {
          labels[f] = (below < lampTop ? Shell : Trim) + 1;
          continue;
        }
        if (below < lampBottom && labels[f] === Metal + 1) {
          labels[f] = Shell + 1;
          continue;
        }
        if (along > 0.45 && below >= lampBottom && below < 0.45 && inset < 0.45) {
          labels[f] = Dark + 1;
          continue;
        }
        if (along > 0.45 && below > 0.45 && below < 0.58 && inset > 0.45 && labels[f] === Dark + 1)
          labels[f] = Shell + 1;
      }
      // Four-material mode maps paired amber indicators to the trim
      // palette. Follow the outer ridge, not the entire rear shell.
      if (
        aligned?.indicators &&
        inset > 0.3 &&
        d[f] > 0.51 &&
        d[f] < 0.62 &&
        below > aligned.end * roofGap &&
        below < 0.55 * roofGap &&
        (up > 0.82 || (out > 0.6 && d[f] > 0.55 && labels[f] === Dark + 1))
      ) {
        labels[f] = Trim + 1;
        continue;
      }
      if (labels[f] !== Shell + 1 || along <= 0.15) continue;
      if (below > (outlet && d[f] < 0.08 ? 0.1 : 0.036) && below < 0.26 && d[f] < 0.15) labels[f] = Trim + 1;
      if ((tail - x[f]) * scale < 0.28 && below > 0.2 && below < 0.42 && d[f] > 0.18 && d[f] < 0.54)
        labels[f] = Dark + 1;
    }
  }
}
