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
  );
  expect([...labels]).toEqual([1, 1, 1, 3, 3, 3, 3]);
});
