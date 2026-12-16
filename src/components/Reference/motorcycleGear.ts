import { Box3, Triangle, Vector3 } from "three";
import { creaseNeighbors } from "./templateBoundary";

export const gearNames = {
  fork: ["前叉下座", "Fork lower"],
  boot: ["前叉护套", "Fork sleeve"],
  caseCover: ["发动机侧盖", "Engine side cover"],
  fins: ["发动机散热片", "Engine cooling fins"],
  header: ["发动机下方排气管", "Lower exhaust pipe"],
  silencer: ["排气消声器", "Exhaust silencer"],
  arm: ["后摇臂侧壁", "Swingarm walls"],
} as const;
type Key = keyof typeof gearNames;
export type GearFit = Partial<Record<Key, number[][]>>;

type Frame = {
  x: Float32Array;
  y: Float32Array;
  z: Float32Array;
  area: Float32Array;
  radius: number;
  direction: number;
  base: number;
};
type Mesh = { vertices: ArrayLike<number>; faces: ArrayLike<number> };
type Range = { firstFace: number; endFace: number };

// The saddle identifies the two chassis objects and establishes forward travel.
// Longitudinal distance is in wheelbases from the front axle. Other distances
// are in wheel radii. Never grow across an assembly seam or onto a wheel.
export function motorcycleGear(mesh: Mesh, sides: Range[], frame: Frame): GearFit {
  const { x, y, z, area, radius, direction, base } = frame;
  const along = (f: number) => 0.5 + direction * x[f];
  const depth = (f: number) => Math.abs(y[f]);
  const band: number[] = [];
  const owners = new Uint8Array(x.length);
  sides.forEach(({ firstFace, endFace }, i) => {
    for (let f = firstFace; f < endFace; f++) {
      if (z[f] < -0.5 || z[f] > 1.9 || depth(f) > 1 || !area[f]) continue;
      band.push(f);
      owners[f] = i + 1;
    }
  });
  const neighbors = creaseNeighbors(mesh, band);
  const used = new Uint8Array(x.length);
  const crease = Math.cos(Math.PI / 12);
  function patches(index: number) {
    const groups = [];
    for (const seed of band) {
      if (owners[seed] !== index || used[seed]) continue;
      const faces = [seed];
      used[seed] = 1;
      let start = Infinity,
        end = -Infinity,
        low = Infinity,
        high = -Infinity,
        inner = Infinity,
        outer = 0,
        size = 0;
      for (let j = 0; j < faces.length; j++) {
        const f = faces[j];
        start = Math.min(start, along(f));
        end = Math.max(end, along(f));
        low = Math.min(low, z[f]);
        high = Math.max(high, z[f]);
        inner = Math.min(inner, depth(f));
        outer = Math.max(outer, depth(f));
        size += area[f];
        neighbors(f, crease, (next) => {
          if (owners[next] === index && !used[next]) {
            used[next] = 1;
            faces.push(next);
          }
        });
      }
      size /= radius * radius;
      if (size >= 0.02)
        groups.push({
          faces,
          start,
          end,
          low,
          high,
          inner,
          outer,
          size,
          span: end - start,
          rise: high - low,
          width: outer - inner,
        });
    }
    return groups;
  }
  type Patch = ReturnType<typeof patches>[number];
  const halves = [patches(1), patches(2)];
  const result: GearFit = {};
  function pair(test: (p: Patch) => boolean) {
    const candidates = halves.map((list) => list.filter(test));
    if (!candidates.every((list) => list.length === 1)) return;
    const [a, b] = candidates.map((list) => list[0]);
    // Reject unpaired nearby brackets. The limits allow asymmetric trim and triangulation.
    if (
      Math.abs(a.start - b.start) > 0.05 ||
      Math.abs(a.end - b.end) > 0.05 ||
      Math.abs(a.low - b.low) > 0.1 ||
      Math.abs(a.high - b.high) > 0.1 ||
      Math.abs(a.outer - b.outer) > 0.08 ||
      Math.min(a.size, b.size) < 0.65 * Math.max(a.size, b.size)
    )
      return;
    return [a, b];
  }
  const sorted = (faces: number[]) => faces.sort((a, b) => a - b);
  // A fork lower straddles the front axle and rises inboard. Follow the
  // sleeve through successive annular folds, stopping short of the fairing.
  const lower = pair(
    (p) =>
      p.start < 0.02 &&
      p.start > -0.08 &&
      p.end > 0.03 &&
      p.end < 0.11 &&
      p.low < 0.08 &&
      p.high > 0.2 &&
      p.high < 0.45 &&
      p.inner > 0.2 &&
      p.outer < 0.7 &&
      p.width > 0.12 &&
      p.width < 0.32,
  );
  if (lower) {
    result.fork = lower.map((p) => sorted(p.faces));
    const boots = lower.map((p, i) => {
      const mid = (p.inner + p.outer) / 2,
        tolerance = p.width * 0.75;
      const near = band.filter(
        (f) => owners[f] === i + 1 && z[f] > p.high && z[f] < 1.25 && Math.abs(depth(f) - mid) < tolerance,
      );
      // Estimate rake by voting for the tube centreline through the axle.
      let slope = 0,
        best = 0;
      for (let n = 2; n <= 14; n++) {
        let score = 0;
        for (const f of near)
          if (Math.hypot((along(f) * base) / radius - (z[f] * n) / 20, depth(f) - mid) < tolerance)
            score += area[f];
        if (score > best) {
          best = score;
          slope = n / 20;
        }
      }
      const inside = new Set(
        near.filter((f) => Math.hypot((along(f) * base) / radius - z[f] * slope, depth(f) - mid) < tolerance),
      );
      // Folds may be sharp, but a bracket inside the envelope is not a sleeve.
      let faces: number[] = [],
        largest = 0;
      for (const seed of inside) {
        inside.delete(seed);
        const component = [seed];
        let size = 0;
        for (let k = 0; k < component.length; k++) {
          size += area[component[k]];
          neighbors(component[k], -1, (next) => {
            if (inside.delete(next)) component.push(next);
          });
        }
        if (size > largest) {
          largest = size;
          faces = component;
        }
      }
      sorted(faces);
      const bins = new Set(faces.map((f) => Math.floor(z[f] * 10)));
      return { faces, slope, bins };
    });
    if (boots.every((b) => b.bins.size >= 8) && Math.abs(boots[0].slope - boots[1].slope) <= 0.1)
      result.boot = boots.map((b) => b.faces);
  }
  // A boxed swingarm has two parallel, longitudinal walls per side.
  // Sprockets and chain runs lack the matching inner wall.
  const walls = halves.map((list) =>
    list
      .filter(
        (p) =>
          p.start > 0.55 &&
          p.start < 0.8 &&
          p.end > 0.83 &&
          p.end < 1.05 &&
          p.span > 0.2 &&
          p.low < 0.12 &&
          p.high < 0.55 &&
          p.rise > 0.15 &&
          p.inner > 0.25 &&
          p.outer < 0.7 &&
          p.width < 0.015 &&
          p.size > 0.13,
      )
      .sort((a, b) => a.inner - b.inner),
  );
  if (
    walls.every(
      (w) =>
        w.length === 2 &&
        w[1].inner - w[0].inner > 0.04 &&
        w[1].inner - w[0].inner < 0.2 &&
        Math.abs(w[0].start - w[1].start) < 0.06,
    ) &&
    walls[0].every((p, i) => Math.abs(p.inner - walls[1][i].inner) < 0.04)
  )
    result.arm = walls.map((w) => sorted(w.flatMap((p) => p.faces)));

  // Repeated, nearly parallel thin plates under the tank. Estimate the
  // inclination from each patch so tilted cylinders are supported too.
  const fins = halves.map((list) => {
    const plates: { p: Patch; mz: number; slope: number }[] = [];
    for (const p of list) {
      if (
        p.start < 0.22 ||
        p.end > 0.59 ||
        p.low < 0.4 ||
        p.high > 1.3 ||
        p.width < 0.09 ||
        p.outer > 0.46 ||
        p.span < 0.11 ||
        p.span > 0.23 ||
        p.rise > 0.27 ||
        p.size < 0.04
      )
        continue;
      let xx = 0,
        xz = 0;
      const mx = (p.start + p.end) / 2,
        mz = (p.low + p.high) / 2;
      for (const f of p.faces) {
        const dx = along(f) - mx;
        xx += dx * dx;
        xz += dx * (z[f] - mz);
      }
      const slope = xz / xx;
      if (p.faces.every((f) => Math.abs(z[f] - mz - slope * (along(f) - mx)) < 0.015))
        plates.push({ p, mz, slope });
    }
    const repeating = plates.filter(
      (a) =>
        plates.filter((b) => Math.abs(a.slope - b.slope) < 0.1 && Math.abs(a.p.start - b.p.start) < 0.07)
          .length >= 6,
    );
    if (new Set(repeating.map((r) => Math.round(r.mz * 40))).size < 6) return [];
    // A finer mesh can roll over the exposed fin edge. Limit growth to
    // 60 degrees and to the measured stack. A 75 degree fold reaches the block.
    const faces = repeating.flatMap((r) => r.p.faces);
    const seen = new Set(faces);
    const start = Math.min(...repeating.map((r) => r.p.start)) - 0.04,
      end = Math.max(...repeating.map((r) => r.p.end)) + 0.04;
    const low = Math.min(...repeating.map((r) => r.p.low)) - 0.08,
      high = Math.max(...repeating.map((r) => r.p.high)) + 0.08;
    for (let i = 0; i < faces.length; i++)
      neighbors(faces[i], 0.5, (f) => {
        if (
          !seen.has(f) &&
          owners[f] === owners[faces[i]] &&
          along(f) >= start &&
          along(f) <= end &&
          z[f] >= low &&
          z[f] <= high &&
          depth(f) < 0.43
        ) {
          seen.add(f);
          faces.push(f);
        }
      });
    return sorted(faces);
  });
  if (fins.every((f) => f.length)) result.fins = fins;

  if (result.fins) {
    const covers = pair(
      (p) =>
        p.start > 0.32 &&
        p.end < 0.58 &&
        p.low > 0.04 &&
        p.high < 0.56 &&
        p.rise > 0.23 &&
        p.rise < 0.55 &&
        p.width < 0.1 &&
        p.inner > 0.28 &&
        p.size > 0.07 &&
        Math.abs((p.span * base) / radius - p.rise) < 0.08,
    );
    if (covers) result.caseCover = covers.map((p) => sorted(p.faces));
  }

  // Require a cylindrical shell that crosses the rear axle above the tire.
  const barrels = pair(
    (p) =>
      p.start > 0.68 &&
      p.start < 0.95 &&
      p.end > 1 &&
      p.end < 1.2 &&
      p.span > 0.075 &&
      p.low > 1 &&
      p.high < 1.85 &&
      p.width > 0.25 &&
      p.width < 0.65 &&
      p.rise > 0.3 &&
      p.rise < 0.8 &&
      p.size > 0.32,
  );
  if (barrels) {
    result.silencer = barrels.map((p) => sorted(p.faces));
    const pipes = pair(
      (p) =>
        p.start > 0.24 &&
        p.start < 0.45 &&
        p.end > 0.5 &&
        p.end < 0.72 &&
        p.low < 0 &&
        p.low > -0.35 &&
        p.high > 0.25 &&
        p.high < 0.58 &&
        p.outer < 0.58 &&
        p.width > 0.25 &&
        p.size > 0.4,
    );
    if (pipes && result.fins) result.header = pipes.map((p) => sorted(p.faces));
  }
  return result;
}

// A nearby rim or fastener may share a fitted part's name. A separate
// region mostly outside both fits must remain available for manual review.
export function matchesGearLocation(
  mesh: Mesh,
  groups: readonly { id: string; fitted?: boolean; faceIndices: number[] }[],
  name: string,
  faces: number[],
) {
  const label = name.trim().toLowerCase();
  const key = /^(曲轴箱侧盖|crankcase side cover)$/.test(label)
    ? "caseCover"
    : (Object.keys(gearNames) as Key[]).find((k) => gearNames[k].some((n) => n.toLowerCase() === label));
  if (!key) return true;
  const anchors = groups.filter((g) => g.fitted && g.id.startsWith(`body:${key}:`));
  if (anchors.length !== 2) return true;
  const point = new Vector3();
  const boxes = anchors.map((g) => {
    const box = new Box3();
    for (const f of g.faceIndices)
      for (let i = 0; i < 3; i++)
        box.expandByPoint(point.fromArray(mesh.vertices, 3 * mesh.faces[3 * f + i]));
    // Leave a quarter of the part span for the lip and neighboring trim.
    const size = box.getSize(point);
    return box.expandByScalar(Math.max(size.x, size.y, size.z) / 4);
  });
  const triangle = new Triangle();
  let inside = 0,
    total = 0;
  for (const f of faces) {
    triangle.a.fromArray(mesh.vertices, 3 * mesh.faces[3 * f]);
    triangle.b.fromArray(mesh.vertices, 3 * mesh.faces[3 * f + 1]);
    triangle.c.fromArray(mesh.vertices, 3 * mesh.faces[3 * f + 2]);
    const area = triangle.getArea();
    total += area;
    triangle.getMidpoint(point);
    if (boxes.some((b) => b.containsPoint(point))) inside += area;
  }
  return inside * 2 >= total;
}
