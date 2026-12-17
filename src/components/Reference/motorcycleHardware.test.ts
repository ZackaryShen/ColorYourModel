import type { RearProfile } from "./motorcycleRear";
import { Vector3 } from "three";
import { expect, it } from "vitest";
import { finishHardware, refineJunctions } from "./motorcycleHardware";
import { extendAccent } from "./fairingPatches";

function joined(secondSide = -1, segments = 16, scale = 1) {
  const vertices: number[] = [],
    faces: number[] = [];
  function cylinder(start: number, end: number, radius: number, count = 16) {
    const firstFace = faces.length / 3,
      offset = vertices.length / 3;
    for (const y of [end, start])
      for (let i = 0; i < count; i++) {
        const angle = (2 * Math.PI * i) / count;
        vertices.push(scale * radius * Math.cos(angle), scale * y, scale * radius * Math.sin(angle));
      }
    for (let i = 0; i < count; i++) {
      const a = offset + i,
        b = offset + ((i + 1) % count);
      faces.push(a, b, a + count, b, b + count, a + count);
    }
    return { firstFace, endFace: faces.length / 3 };
  }
  const sides = [cylinder(0, 0.16, 0.075), cylinder(0, secondSide * 0.16, 0.075)];
  const pin = cylinder(-0.15, 0.15, 0.07, segments);
  const labels = new Uint8Array(faces.length / 3).fill(2);
  labels[1] = 0;
  finishHardware(
    { vertices, faces },
    [pin, ...sides],
    sides,
    {
      front: new Vector3(),
      along: new Vector3(1, 0, 0),
      across: new Vector3(0, 1, 0),
      up: new Vector3(0, 0, 1),
      radius: scale,
    },
    labels,
  );
  return labels;
}
it("matches two socket walls and a pin at different scales without claiming hidden faces", () => {
  const result = joined();
  expect(joined(-1, 16, 50)).toEqual(result);
  expect(result[1]).toBe(0);
  expect(result.filter((n) => n === 3)).toHaveLength(result.length - 1);
});
it("rejects square stock, a missing socket and duplicate sockets on the same side", () => {
  for (const values of [joined(-1, 4), joined(0), joined(1)]) expect(values.includes(3)).toBe(false);
});
it("allows only the near side of a thin bevel and stops at a discontinuity", () => {
  for (const band of [
    [1, 2, 3, 4, 5],
    [5, 4, 3, 2, 1],
  ]) {
    const labels = new Uint8Array([4, 2, 2, 2, 2, 3]);
    const to = new Int32Array(18),
      widths = new Float32Array(18);
    for (const f of band) {
      to[3 * f] = f - 1;
      widths[3 * f] = f === 4 ? 0 : 0.02;
    }
    extendAccent(band, labels, to, widths);
    expect([...labels]).toEqual([4, 4, 4, 2, 2, 3]);
  }
});
it("limits fork extension to the measured rake, span and unassigned hardware", () => {
  const labels = new Uint8Array([1, 1, 3, 3, 3, 3, 3]);
  const band = [0, 1, 2, 3, 4, 5, 6];
  refineJunctions(
    band,
    ["boot", "boot", undefined, "fork"],
    labels,
    4,
    Float32Array.of(0.04, 0.12, 0.13, 0.13, 0.13, 0.13, 0.16),
    Float32Array.of(0.3, 0.5, 0.4, 0.4, 0.7, 0, 0.4),
    Float32Array.of(0.4, 1.2, 1.3, 1.3, 1.3, 1.3, 1.6),
    new Float32Array(7).fill(1),
    new Float32Array(21),
  );
  expect([...labels]).toEqual([1, 1, 1, 3, 3, 3, 3]);
});

type Sample = [
  part: string | undefined,
  label: number,
  x: number,
  depth: number,
  height: number,
  along: number,
  out: number,
  up: number,
];
function refine(samples: Sample[], rear: RearProfile | null = null) {
  const labels = Uint8Array.from(samples, (s) => s[1]);
  refineJunctions(
    samples.map((_, i) => i),
    samples.map((s) => s[0]),
    labels,
    4,
    Float32Array.from(samples, (s) => s[2]),
    Float32Array.from(samples, (s) => s[3]),
    Float32Array.from(samples, (s) => s[4]),
    new Float32Array(samples.length).fill(1),
    Float32Array.from(samples.flatMap((s) => [s[5], s[6], s[7]])),
    rear,
  );
  return [...labels];
}

it("measures the insert from the silencer span and leaves adjacent parts and partial fits alone", () => {
  const samples: Sample[] = [
    ["silencer", 3, 0.84, 0.4, 1.3, 0, -1, 0],
    ["silencer", 1, 1.04, 0.4, 1.3, 0, -1, 0],
    ["silencer", 3, 1.04, 0.4, 1.3, 0, 1, 0],
    ["arm", 3, 1.04, 0.4, 1.3, 0, 1, 0],
    ["silencer", 0, 1.6, 0.4, 1.3, 0, -1, 0],
  ];
  expect(refine(samples)).toEqual([1, 3, 1, 3, 0]);
  expect(refine(samples.slice(1))).toEqual([1, 3, 3, 0]);
});

it("separates the lamp, roof and lower return only behind a fitted exhaust", () => {
  const tail: Sample[] = [
    [undefined, 4, 1.2, 0.1, 2.35, 0, 0, 1],
    [undefined, 2, 1.2, 0.1, 2.23, 1, 0, 0],
    [undefined, 2, 1.2, 0.3, 2.03, 1, 0, 0],
    [undefined, 2, 1.2, 0, 2.23, 1, 0, 0],
    [undefined, 2, 1.2, 0.1, 2.23, -1, 0, 0],
  ];
  expect(refine(tail)).toEqual([4, 2, 2, 2, 2]);
  expect(refine([...tail, ["silencer", 1, 0.85, 0.3, 1.4, 0, 1, 0], ["silencer", 1, 1.08, 0.3, 1.4, 0, 1, 0]])).toEqual(
    [2, 4, 1, 2, 2, 1, 1],
  );
});

it("keeps a forward crankcase wall metallic next to a sloping recess and an inset fold", () => {
  const faces: Sample[] = [
    [undefined, 3, 0.5, 0.25, 0.8, -0.8, 0, -0.6],
    [undefined, 3, 0.5, 0.25, 0.8, -1, 0, 0],
    ["case", 3, 0.5, 0.25, 0.8, -0.8, 0, -0.6],
    [undefined, 2, 0.4, 0.35, 1.1, 0, -0.6, 0.8],
    [undefined, 2, 0.4, 0.35, 1.1, 0, 0.6, 0.8],
  ];
  expect(refine(faces)).toEqual([3, 3, 3, 2, 2]);
  expect(
    refine([...faces, ["cylinder", 1, 0.35, 0.25, 0.6, 0, 1, 0], ["cylinder", 1, 0.5, 0.3, 1.1, 0, 1, 0]]),
  ).toEqual([1, 3, 3, 4, 2, 1, 1]);
});

it("distinguishes exposed support and painted flank at the same offset from the fork", () => {
  expect(
    refine([
      ["boot", 1, 0.04, 0.3, 0.4, 0, 1, 0],
      ["boot", 1, 0.12, 0.5, 1.2, 0, 1, 0],
      [undefined, 3, 0.2125, 0.75, 1.2, 1, 0, 0],
      [undefined, 2, 0.2125, 0.75, 1.2, 0, 1, 0],
      [undefined, 3, 0.4, 0.75, 1.2, 1, 0, 0],
    ]),
  ).toEqual([1, 1, 2, 3, 3]);
});

const barrels: Sample[] = [
  ["silencer", 1, 0.85, 0.4, 1.3, 0, 1, 0],
  ["silencer", 1, 1.08, 0.24, 1.25, 0, 1, 0],
  ["silencer", 1, 1.08, 0.64, 1.65, 0, 1, 0],
];
it("uses a matching rear elevation for the lamp but never crosses the seam or overwrites fitted parts", () => {
  const rear = { start: 0.15, end: 0.25, spacing: 0.98, indicators: true };
  const model: Sample[] = [
    ...barrels,
    [undefined, 2, 1.22, 0.25, 2.35, 0, 0, 1],
    [undefined, 2, 1.18, 0.11, 2.24, 1, 0, 0],
    [undefined, 2, 1.18, 0.11, 2.18, 1, 0, 0],
    [undefined, 2, 1.18, 0.001, 2.18, 1, 0, 0],
    [undefined, 2, 1.12, 0.56, 2.01, 0, 0, 1],
    ["panel", 2, 1.12, 0.56, 2.01, 0, 0, 1],
  ];
  expect(refine(model, rear).slice(3)).toEqual([2, 2, 4, 2, 4, 2]);
  expect(refine(model, { ...rear, spacing: 1.6 })).toEqual(refine(model));
  expect(refine(model).slice(3)).toEqual([2, 4, 4, 2, 2, 2]);
  expect(refine(model, { ...rear, indicators: false }).slice(-2)).toEqual([2, 2]);
});
it("distinguishes the recessed exhaust bore and collar from the raised metal ring without a back photo", () => {
  const tips: Sample[] = [
    [undefined, 3, 1.1, 0.44, 1.45, 1, 0, 0],
    [undefined, 3, 1.13, 0.54, 1.45, 1, 0, 0],
    [undefined, 3, 1.09, 0.62, 1.45, 0.18, 0.98, 0],
    [undefined, 3, 1.09, 0.62, 1.45, -0.18, 0.98, 0],
  ];
  expect(refine([...barrels, ...tips]).slice(-4)).toEqual([1, 3, 1, 3]);
  expect(refine([...barrels.slice(0, 2), ...tips]).slice(-4)).toEqual([3, 3, 3, 3]);
});
it("matches the central shroud web to the fitted fork rake", () => {
  expect(
    refine([
      ["boot", 1, 0.04, 0.3, 0.4, 0, 1, 0],
      ["boot", 1, 0.12, 0.5, 1.2, 0, 1, 0],
      [undefined, 3, 0.22, 0.06, 1.2, 0.9, 0.24, 0.36],
      [undefined, 3, 0.22, 0.06, 1.2, 0.9, 0.43, 0],
    ]),
  ).toEqual([1, 1, 2, 3]);
});
