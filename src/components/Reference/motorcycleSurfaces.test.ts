import { matchesGearLocation } from "./motorcycleGear";
import { expect, it } from "vitest";
import { motorcycleSurfaces } from "./motorcycleSurfaces";

const wheels = [-2, 2].map((x) => ({ center: [x, 0, 0], axle: 1, radius: 1 }));

function fixture(flat = false, mismatch = false, covered = false) {
  const vertices: number[] = [],
    faces: number[] = [];
  function strip(sign: number, shift: number, dz: number) {
    const start = vertices.length / 3;
    for (let k = -10; k <= 10; k++) {
      const x = k / 10;
      const z = 1.6 + (flat ? 0 : x * x * 0.3) + dz;
      vertices.push(x + shift, 0, z, x + shift, sign * 0.2, z, x + shift, sign * 0.4, z);
      const i = start + (k + 10) * 3;
      if (k > -10) faces.push(i - 3, i - 2, i, i, i - 2, i + 1, i - 2, i - 1, i + 1, i + 1, i - 1, i + 2);
    }
  }
  strip(-1, 0.5, 0);
  strip(1, mismatch ? 0 : 0.5, 0);
  if (covered) strip(1, 0.5, 0.5);
  const mesh = { faces, vertices };
  const ranges = [
    { firstFace: 0, endFace: 80 },
    { firstFace: 80, endFace: faces.length / 3 },
  ];
  return { mesh, ranges };
}

it("finds stable recessed surfaces in the wheel frame without merging opposite objects", () => {
  const { mesh, ranges } = fixture();
  const sides = motorcycleSurfaces(mesh, ranges, wheels)?.saddle;
  expect(sides?.map((s) => s.length)).toEqual([80, 80]);
  expect(motorcycleSurfaces(mesh, ranges, [...wheels].reverse())?.saddle).toEqual(sides);
  const rotated = mesh.vertices.map((v, i) => (i % 3 === 2 ? -v : v));
  expect(motorcycleSurfaces({ ...mesh, vertices: rotated }, ranges, wheels)?.saddle).toEqual(sides);
});

it("rejects a flat deck, an unmatched pair, an occluded seat or missing wheels", () => {
  for (const { mesh, ranges } of [fixture(true), fixture(false, true), fixture(false, false, true)])
    expect(motorcycleSurfaces(mesh, ranges, wheels)).toBeUndefined();
  const { mesh, ranges } = fixture();
  expect(motorcycleSurfaces(mesh, ranges, wheels.slice(1))).toBeUndefined();
});

it("requires twin covers at the higher, inboard saddle lip before suggesting side panels", () => {
  const { mesh } = fixture();
  // Raise the inboard lip and add an inboard sloping cover and an outboard panel on each object.
  for (let i = 0; i < mesh.vertices.length; i += 3) mesh.vertices[i + 2] += (0.5 - mesh.vertices[i]) * 0.1;
  function plane(side: number, outer: boolean, shift = 0) {
    const base = mesh.vertices.length / 3;
    const x = outer ? -1 : -1.1;
    const y = outer ? 0.43 : 0.05;
    const z = outer ? 1.2 : 1.4;
    for (let i = 0; i <= 6; i++) {
      for (let k = 0; k <= 4; k++) {
        const t = k / 4;
        mesh.vertices.push(
          x + i * 0.15 + shift,
          side * (y * (1 - t) + (outer ? 0.65 : 0.45) * t),
          z * (1 - t) + (outer ? 1.52 : 2.1) * t,
        );
        const j = base + i * 5 + k;
        if (i && k) mesh.faces.push(j - 6, j - 5, j - 1, j - 1, j - 5, j);
      }
    }
  }
  const ranges = [
    { firstFace: 0, endFace: 176 },
    { firstFace: 176, endFace: 352 },
  ];
  const back = mesh.faces.splice(80 * 3);
  plane(-1, false);
  plane(-1, true);
  mesh.faces.push(...back);
  plane(1, false);
  plane(1, true);
  const result = motorcycleSurfaces(mesh, ranges, wheels);
  expect(result?.tank?.map((f) => f.length)).toEqual([48, 48]);
  expect(result?.panel?.map((f) => f.length)).toEqual([48, 48]);
  expect(motorcycleSurfaces(mesh, ranges, [...wheels].reverse())).toEqual(result);
  // An extra strip on only one side touches the lip but has no matching partner.
  plane(1, true, -0.3);
  ranges[1].endFace += 48;
  expect(motorcycleSurfaces(mesh, ranges, wheels)?.panel).toEqual(result?.panel);
  plane(1, true);
  ranges[1].endFace += 48;
  expect(motorcycleSurfaces(mesh, ranges, wheels)?.panel).toBeUndefined();
  ranges[1].endFace = 256;
  expect(motorcycleSurfaces(mesh, ranges, wheels)?.panel).toBeUndefined();
});

function runningGear(missing = false, scale = 1, connected = false) {
  const { mesh } = fixture();
  for (let i = 0; i < mesh.vertices.length; i += 3) mesh.vertices[i + 2] += (0.5 - mesh.vertices[i]) * 0.1;
  const other = mesh.faces.splice(240);
  function strip(rows: number[][]) {
    const first = mesh.vertices.length / 3;
    for (const row of rows) mesh.vertices.push(...row);
    for (let i = first; i < first + rows.length * 2 - 2; i += 2)
      mesh.faces.push(i, i + 1, i + 2, i + 2, i + 1, i + 3);
  }
  const ranges = [];
  for (const side of [-1, 1]) {
    const firstFace = side < 0 ? 0 : mesh.faces.length / 3;
    if (side > 0) mesh.faces.push(...other);
    const steps = Array.from({ length: 13 }, (_, i) => i / 12);
    // Thin wall planes, with a third unrelated plate far outside the arm.
    const armStart = mesh.vertices.length / 3;
    for (const y of [0.38, 0.48, 0.85]) {
      if (missing && side > 0 && y === 0.48) continue;
      strip(
        steps.map((t) => [
          0.6 + 1.2 * t,
          y * side,
          0.14 - 0.18 * t,
          0.6 + 1.2 * t,
          y * side,
          0.36 - 0.18 * t,
        ]),
      );
    }
    if (connected) {
      // Bridge the real walls but leave the outer plate disconnected.
      for (let i = 0; i < 12; i++) {
        const j = armStart + i * 2 + 1;
        mesh.faces.push(j, j + 26, j + 2, j + 2, j + 26, j + 28);
      }
    }
    const finStart = mesh.vertices.length / 3;
    for (let i = 0; i < (missing ? 2 : 8); i++) {
      const z = 0.6 + i * 0.05;
      strip(steps.map((t) => [-0.68 + t * 0.66, side * 0.06, z, -0.68 + t * 0.66, side * 0.36, z]));
    }
    if (connected) {
      for (let i = 0; i < 7; i += 2) {
        const j = finStart + i * 26 + 1;
        for (let k = j; k < j + 24; k += 2) mesh.faces.push(k, k + 26, k + 2, k + 2, k + 26, k + 28);
      }
    }
    const circle = Array.from({ length: 49 }, (_, i) => (i * Math.PI) / 24);
    if (!missing || side < 0) {
      const v = mesh.vertices.length / 3;
      mesh.vertices.push(-0.12, side * 0.4, 0.3);
      circle.forEach((t, i) => {
        mesh.vertices.push(-0.12 + 0.2 * Math.cos(t), side * 0.4, 0.3 + 0.2 * Math.sin(t));
        if (i) mesh.faces.push(v, v + i, v + i + 1);
      });
      if (connected) {
        circle.forEach((t, i) => {
          mesh.vertices.push(-0.12 + 0.2 * Math.cos(t), side * 0.37, 0.3 + 0.2 * Math.sin(t));
          const k = v + i;
          if (i) mesh.faces.push(k, k + 49, k + 1, k + 1, k + 49, k + 50);
        });
      }
      strip(
        circle.map((t) => [
          -0.7,
          side * (0.24 + 0.21 * Math.cos(t)),
          0.18 + 0.22 * Math.sin(t),
          0.5,
          side * (0.24 + 0.21 * Math.cos(t)),
          0.1 + 0.22 * Math.sin(t),
        ]),
      );
      strip(
        circle.map((t) => [
          1.4,
          side * (0.4 + 0.2 * Math.cos(t)),
          1.3 + 0.2 * Math.sin(t),
          2.35,
          side * (0.4 + 0.2 * Math.cos(t)),
          1.5 + 0.2 * Math.sin(t),
        ]),
      );
      function tube(start: number, end: number, r: number) {
        const first = mesh.vertices.length / 3;
        steps.forEach((step, j) => {
          const z = start + step * (end - start);
          circle.forEach((t, i) => {
            const k = first + j * 49 + i;
            mesh.vertices.push(-2 + 0.43 * z + r * Math.cos(t), side * (0.4 + r * Math.sin(t)), z);
            if (i && j) mesh.faces.push(k - 50, k - 49, k - 1, k - 1, k - 49, k);
          });
        });
      }
      tube(0, 0.32, 0.1);
      tube(0.36, 1.2, 0.12);
      // A disconnected bracket in the tube envelope must stay out.
      strip([
        [-1.7, 0.4 * side, 0.68, -1.7, 0.4 * side, 0.69],
        [-1.69, 0.4 * side, 0.68, -1.69, 0.4 * side, 0.69],
      ]);
    }
    ranges.push({ firstFace, endFace: mesh.faces.length / 3 });
  }
  if (scale === 1) return motorcycleSurfaces(mesh, ranges, wheels);
  const scaled = wheels.map((w) => ({
    ...w,
    center: w.center.map((v) => v * scale),
    radius: w.radius * scale,
  }));
  return motorcycleSurfaces(
    { ...mesh, vertices: mesh.vertices.map((v) => v * scale) },
    ranges,
    scaled.reverse(),
  );
}

it("keeps the fork, paired swingarm walls, engine fins and silencers separate", () => {
  const fit = runningGear()!;
  expect(fit.arm?.map((g) => g.length)).toEqual([48, 48]);
  expect(fit.fins?.map((g) => g.length)).toEqual([192, 192]);
  expect(fit.caseCover?.map((g) => g.length)).toEqual([48, 48]);
  expect(fit.header?.map((g) => g.length)).toEqual([96, 96]);
  expect(fit.silencer?.map((g) => g.length)).toEqual([96, 96]);
  expect(fit.fork?.map((g) => g.length)).toEqual([1152, 1152]);
  expect(fit.boot?.map((g) => g.length)).toEqual([1152, 1152]);
  const faces = Object.values(fit).flat(2);
  expect(new Set(faces).size).toBe(faces.length);
});
it("abstains on a lone fork or silencer, two fins and a missing swingarm wall", () => {
  const fit = runningGear(true)!;
  expect(fit.saddle).toHaveLength(2);
  for (const key of ["fork", "arm", "boot", "fins", "silencer"] as const) expect(fit[key]).toBeUndefined();
});

it("checks a repeated cover name against both fitted sides without vetoing nearby trim", () => {
  const vertices = [0, 1, 0.05, 3].flatMap((x) => [x, 0, 0, x, 1, 0, x, 0, 1]);
  const mesh = { vertices, faces: Array.from({ length: 12 }, (_, i) => i) };
  const anchors = [0, 1].map((i) => ({ id: "body:caseCover:" + i, fitted: true, faceIndices: [i] }));
  const matches = (name: string, faces: number[]) => matchesGearLocation(mesh, anchors, name, faces);
  expect(matches("发动机侧盖", [3])).toBe(false);
  expect(matches("Crankcase side cover", [3])).toBe(false);
  expect(matches("Engine side cover", [2])).toBe(true);
  expect(matches("车架", [3])).toBe(true);
  expect(matchesGearLocation(mesh, anchors.slice(1), "发动机侧盖", [3])).toBe(true);
});

it("preserves mechanical face ownership after scaling and reversing the axle order", () => {
  expect(runningGear(false, 12)).toEqual(runningGear());
});

it("follows boxed arm edges, case lips and repeated cylinder walls without stealing detached faces", () => {
  const fit = runningGear(false, 1, true)!;
  expect(fit.arm?.map((s) => s.length)).toEqual([72, 72]);
  expect(fit.caseCover?.map((s) => s.length)).toEqual([144, 144]);
  expect(fit.cylinder?.map((s) => s.length)).toEqual([96, 96]);
  const ids = Object.values(fit).flat(2);
  expect(new Set(ids).size).toBe(ids.length);
  expect(runningGear()!.cylinder).toBeUndefined();
});
