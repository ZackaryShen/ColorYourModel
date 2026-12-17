import { motorcycleGear, type GearFit } from "./motorcycleGear";
import { Vector3 } from "three";
import { creaseNeighbors } from "./templateBoundary";

type Wheel = { center: number[]; axle: number; radius: number };
type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };
type Range = { firstFace: number; endFace: number };

export type BodyFit = GearFit & { saddle: number[][]; tank?: number[][]; panel?: number[][] };

// Find a split saddle in the original assembly. Work in wheelbase and tire-radius
// units so the result does not depend on the camera, scale or wheel order.
export function motorcycleSurfaces(mesh: Mesh, ranges: Range[], wheels: Wheel[]): BodyFit | undefined {
  if (wheels.length !== 2 || wheels[0].axle !== wheels[1].axle) return;
  const [a, b] = wheels;
  const radius = (a.radius + b.radius) / 2;
  const origin = new Vector3().fromArray(a.center).lerp(new Vector3().fromArray(b.center), 0.5);
  const lateral = new Vector3().setComponent(a.axle, 1);
  const along = new Vector3()
    .fromArray(b.center)
    .sub(new Vector3().fromArray(a.center))
    .setComponent(a.axle, 0);
  const base = along.length();
  if (!(radius > 0 && base > 2 * radius)) return;
  const up = along.normalize().clone().cross(lateral);
  const count = mesh.faces.length / 3;
  const x = new Float32Array(count),
    y = new Float32Array(count),
    z = new Float32Array(count);
  const area = new Float32Array(count);
  const va = new Vector3(),
    vb = new Vector3(),
    vc = new Vector3(),
    center = new Vector3();
  let min = 0,
    max = 0;
  for (let f = 0; f < count; f++) {
    va.fromArray(mesh.vertices, mesh.faces[3 * f] * 3);
    vb.fromArray(mesh.vertices, mesh.faces[3 * f + 1] * 3);
    vc.fromArray(mesh.vertices, mesh.faces[3 * f + 2] * 3);
    center
      .copy(va)
      .add(vb)
      .add(vc)
      .multiplyScalar(1 / 3)
      .sub(origin);
    x[f] = center.dot(along) / base;
    y[f] = center.dot(lateral) / radius;
    z[f] = center.dot(up) / radius;
    area[f] = vb.sub(va).cross(vc.sub(va)).length() / 2;
    min = Math.min(z[f], min);
    max = Math.max(z[f], max);
  }
  // The chassis must rise clearly above the wheels on just one side of the axle line.
  if (Math.max(max, -min) < 1.5 * Math.min(max, -min)) return;
  const band: number[] = [];
  const owner = new Int32Array(count).fill(-1);
  ranges.forEach(({ firstFace, endFace }, i) => {
    for (let f = firstFace; f < endFace; f++) {
      if (-min > max) z[f] *= -1;
      if (Math.abs(x[f]) < 0.5 && z[f] > 1 && area[f] > 0) {
        band.push(f);
        owner[f] = i;
      }
    }
  });
  if (!band.length) return;
  const neighbors = creaseNeighbors(mesh, band);
  // Compare a tight growth with a looser one. A large area jump means the
  // patch has crossed a fillet onto the tank or adjacent fairing.
  function components(degrees: number) {
    const cosine = Math.cos((degrees * Math.PI) / 180);
    const ids = new Int32Array(count).fill(-1);
    const groups: number[][] = [];
    for (const seed of band) {
      if (ids[seed] >= 0) continue;
      const faces = [seed];
      ids[seed] = groups.length;
      for (let i = 0; i < faces.length; i++) {
        neighbors(faces[i], cosine, (next) => {
          if (ids[next] < 0 && owner[next] === owner[seed]) {
            ids[next] = ids[seed];
            faces.push(next);
          }
        });
      }
      groups.push(faces);
    }
    return { ids, groups };
  }
  // SB-555V angle sweep: 10° isolates the tank, 15° retains the rolled saddle
  // edge, 18° spills into the tank. Require 85% area support at the tighter angle.
  const tight = components(10);
  const areas = tight.groups.map((group) => group.reduce((s, f) => s + area[f], 0));
  const profiles: {
    faces: number[];
    start: number;
    end: number;
    roof: Float32Array;
    total: number;
    side: number;
  }[] = [];
  for (const faces of components(15).groups) {
    if (faces.length < 10) continue;
    let start = Infinity,
      end = -Infinity,
      left = Infinity,
      right = -Infinity,
      total = 0,
      stable = 0;
    for (const f of faces) {
      start = Math.min(start, x[f]);
      end = Math.max(end, x[f]);
      left = Math.min(left, y[f]);
      right = Math.max(right, y[f]);
      total += area[f];
      stable = Math.max(stable, areas[tight.ids[f]]);
    }
    const span = end - start;
    // Each half touches the centre plane and is narrower than one tire radius.
    if (
      stable < 0.85 * total ||
      span < 0.25 ||
      span > 0.65 ||
      Math.abs((start + end) / 2) > 0.3 ||
      right - left < 0.2 ||
      right - left > 0.85 ||
      Math.min(Math.abs(left), Math.abs(right)) > 0.15
    )
      continue;
    const roof = new Float32Array(10);
    const bin = (f: number) => Math.min(9, Math.floor((10 * (x[f] - start)) / span));
    for (const f of faces) roof[bin(f)] = Math.max(roof[bin(f)], z[f]);
    if (roof.some((h) => h <= 1 || h > 2.6)) continue;
    const middle = (roof[4] + roof[5]) / 2;
    if (Math.min(roof[0], roof[9]) - middle < 0.1) continue;
    // Reject recessed underbody parts hidden below the actual roof.
    const covered = new Set<number>();
    for (const f of band) {
      if (x[f] >= start && x[f] <= end && z[f] > roof[bin(f)] + 0.1) covered.add(bin(f));
    }
    if (covered.size > 2) continue;
    profiles.push({ faces, start, end, roof, total, side: Math.sign(left + right) });
  }
  if (profiles.length !== 2) return;
  const [p, q] = profiles;
  if (
    owner[p.faces[0]] === owner[q.faces[0]] ||
    p.side === q.side ||
    Math.max(Math.abs(p.start - q.start), Math.abs(p.end - q.end)) > 0.05 ||
    Math.min(p.total, q.total) < 0.8 * Math.max(p.total, q.total) ||
    p.roof.some((h, i) => Math.abs(h - q.roof[i]) > 0.1)
  )
    return;
  const fit: BodyFit = { saddle: profiles.map((p) => p.faces.sort((a, b) => a - b)) };
  // Orient the saddle only when the higher lip also lies closer to the wheelbase centre.
  const highStart = p.roof[0] > p.roof[9];
  for (const { start, end, roof } of profiles) {
    const nearerStart = Math.abs(start) < Math.abs(end);
    if (Math.abs(roof[0] - roof[9]) < 0.1 || roof[0] > roof[9] !== highStart || highStart !== nearerStart)
      return fit;
  }
  const direction = highStart ? 1 : -1;
  Object.assign(fit, motorcycleGear(mesh, profiles.map(p => ranges[owner[p.faces[0]]]),
    {x,y,z,area,radius,direction,base, profile(vertex) {
      va.fromArray(mesh.vertices, 3*vertex).sub(origin);
      return [direction*va.dot(along)/radius, (-min>max ? -1 : 1)*va.dot(up)/radius];
    }}));
  const lip = direction * (highStart ? p.start : p.end);
  const height = Math.max(p.roof[0], p.roof[9]);
  const seat = new Set(fit.saddle.flat());
  function covers(groups: number[][], tanks?: { start: number; end: number; width: number }[]) {
    const outer = !!tanks;
    const matches = [];
    for (const faces of groups) {
      if (faces.length < 10 || faces.some((f) => seat.has(f))) continue;
      let start = Infinity,
        end = -Infinity,
        inner = Infinity,
        width = 0,
        low = Infinity,
        high = -Infinity,
        total = 0;
      for (const f of faces) {
        start = Math.min(start, x[f] * direction);
        end = Math.max(end, x[f] * direction);
        inner = Math.min(inner, Math.abs(y[f]));
        width = Math.max(width, Math.abs(y[f]));
        low = Math.min(low, z[f]);
        high = Math.max(high, z[f]);
        total += area[f];
      }
      // Require a broad shell straddling the lip. The side panel sits below
      // the raised end and farther outboard than the main cover.
      if (
        start >= lip ||
        end <= lip ||
        end - start < 0.12 ||
        end - start > 0.32 ||
        low < 1.1 ||
        total < 0.08 * radius * radius
      )
        continue;
      if (
        outer
          ? inner < 0.3 ||
            width < 0.5 ||
            width > 0.9 ||
            high > height - 0.2 ||
            high < height - 0.7 ||
            high - low < 0.2
          : inner > 0.25 || width > 0.6 || width < 0.25 || Math.abs(high - height) > 0.25 || high - low < 0.5
      )
        continue;
      const index = profiles.findIndex((s) => owner[s.faces[0]] === owner[faces[0]]);
      if (index < 0 || faces.some((f) => y[f] * profiles[index].side < -0.05)) continue;
      if (tanks) {
        const tank = tanks[index];
        // A forward strip can touch the lip too. Most of the panel must
        // be alongside the tank and its outer edge must project beyond it.
        const overlap = Math.min(end, tank.end) - Math.max(start, tank.start);
        if (overlap < (end - start) / 2 || width <= tank.width) continue;
      }
      matches.push({ faces, index, total, start, end, high, low, width });
    }
    // An additional one-sided trim strip is harmless. Two credible pairs
    // are ambiguous, so keep the CYM partition in that case.
    let pair: typeof matches | undefined;
    for (const left of matches) {
      if (left.index !== 0) continue;
      for (const right of matches) {
        if (
          right.index !== 1 ||
          Math.min(left.total, right.total) < 0.75 * Math.max(left.total, right.total) ||
          Math.abs(left.start - right.start) > 0.05 ||
          Math.abs(left.end - right.end) > 0.05 ||
          Math.abs(left.low - right.low) > 0.1 ||
          Math.abs(left.high - right.high) > 0.1 ||
          Math.abs(left.width - right.width) > 0.1
        )
          continue;
        if (pair) return;
        pair = [left, right];
      }
    }
    return pair;
  }
  const tanks = covers(tight.groups);
  if (!tanks) return fit;
  fit.tank = tanks.map((m) => m.faces.sort((a, b) => a - b));
  // The flatter side sheet needs a tighter cutoff to stop at its shallow front seam.
  fit.panel = covers(components(6).groups, tanks)?.map((m) => m.faces.sort((a, b) => a - b));
  return fit;
}
