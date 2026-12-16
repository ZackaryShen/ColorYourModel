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
