// @vitest-environment node
import { expect, it, vi } from "vitest";
import { createOpenSCAD } from "openscad-wasm";
import { seedVolumes } from "./whiteSeedVolume";

const v: number[] = [], f: number[] = [];
// Two almost-coincident, unconnected sheets.
for (const z of [0, .001]) {
  const start = v.length / 3;
  for (let x = 0; x <= 50; x++) {
    const i = v.length / 3;
    v.push(x, 0, z, x, 1, z);
    if (i > start) f.push(i-2, i, i+1, i-2, i+1, i-1);
  }
}
const vertices = Float32Array.from(v), faces = Uint32Array.from(f);
const parent = Array.from({length:f.length / 3}, (_, i) => i);
const observations = [
  {view:"front", positive:[12], negative:[94]},
  {view:"side", positive:[16], negative:[96]},
];

it("expands only on the seeded surface within each reconstructed solid", async () => {
  const result = await seedVolumes(vertices, faces, parent, observations, async source => {
    const scad = await createOpenSCAD({print() {}, printErr() {}});
    return scad.renderToStl(source);
  });
  expect(result?.positive.length).toBeGreaterThan(2);
  expect(result?.negative.length).toBeGreaterThan(2);
  expect(result?.positive.every(id => id < 24)).toBe(true);
  expect(result?.negative.every(id => id < 100 && id > 85)).toBe(true);
});

it("rejects unsupported, conflicting and out-of-parent evidence before calling CAD", async () => {
  const render = vi.fn();
  for (const rows of [[observations[0],observations[0]],
    [observations[0], {...observations[1], positive:[94]}],
    [observations[0], {...observations[1], positive:[900]}]]) {
    expect(await seedVolumes(vertices, faces, parent, rows, render)).toBeUndefined();
  }
  expect(render).not.toHaveBeenCalled();
});
