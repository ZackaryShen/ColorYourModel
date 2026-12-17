import { Vector3 } from "three";
import { refinePanels } from "./fairingPatches";
import { expect, it } from "vitest";
import { hasSeparatedTrim, panelFinish, type Patch, Finish } from "./fairingFinish";

const strip: Patch = {
  x: 0.83,
  depth: 0.7,
  height: 1.5,
  span: 0.35,
  width: 0.25,
  rise: 0.85,
  along: -0.42,
  outward: 0.7,
  up: 0.38,
  area: 0.25,
};
const point = { x: 0.83, depth: 0.7, height: 1.5 };
const choose = (patch: Patch, base = Finish.Shell) => panelFinish(patch, point, base, "", 4);

it("distinguishes the raised sweep from the return and roof with the same footprint", () => {
  expect(choose(strip)).toBe(Finish.Trim);
  expect(choose({ ...strip, up: -0.28, along: 0.1 }, Finish.Trim)).toBe(Finish.Shell);
  expect(choose({ ...strip, up: 0.69 }, Finish.Trim)).toBe(Finish.Shell);
});
it("retains the front fender roof and refuses to carry its highlight down the fork", () => {
  const fender = { ...strip, x: 0, depth: 0.18, height: 1.65 };
  expect(choose({ ...fender, up: -0.9 })).toBe(Finish.Trim);
  expect(choose({ ...fender, up: 0.65 })).toBe(Finish.Shell);
  expect(choose({ ...fender, height: 0.25 }, Finish.Metal)).toBe(Finish.Metal);
});
it("requires separated red accents in a single photo, including shadowed trim", () => {
  const data = new Uint8ClampedArray(128 * 128 * 4);
  const paint = (x: number) => {
    for (let i = 0; i < 80; i++) data.set([75, 15, 20, 255], (128 * i + x) * 4);
  };
  paint(26);
  expect(hasSeparatedTrim({ data, width: 128 })).toBe(false);
  paint(96);
  expect(hasSeparatedTrim({ data, width: 128 })).toBe(true);
});

it("keeps the exhaust separate from the upswept side and preserves the center seam", () => {
  expect(panelFinish(strip, point, Finish.Dark, "silencer", 4)).toBe(Finish.Dark);
  expect(panelFinish(strip, { ...point, depth: 0 }, Finish.Metal, "", 4)).toBe(Finish.Metal);
});

it("does not propagate a finish across a missing face or a separate authored part", () => {
  const vertices = [0, 0.2, 1.6, 0, 0.53, 1.6, 0.5, 0.2, 1.6, 0.5, 0.53, 1.6, 0.5, 0.530001, 1.6];
  const frame = {
    front: new Vector3(),
    along: new Vector3(1, 0, 0),
    across: new Vector3(0, 1, 0),
    up: new Vector3(0, 0, 1),
    base: 4,
    radius: 1,
  };
  // The missing triangle must remain unlabelled.
  const mesh = { vertices, faces: [0, 1, 2, 2, 1, 3, 2, 3, 4] };
  const labels = new Uint8Array([2, 0, 3]);
  refinePanels(
    mesh,
    [
      { firstFace: 0, endFace: 2 },
      { firstFace: 2, endFace: 3 },
    ],
    frame,
    labels,
    [],
  );
  expect([...labels]).toEqual([4, 0, 3]);
  const split = new Uint8Array([2, 3]);
  const touching = { vertices, faces: [0, 1, 2, 2, 1, 3] };
  refinePanels(
    touching,
    [
      { firstFace: 0, endFace: 1 },
      { firstFace: 1, endFace: 2 },
    ],
    frame,
    split,
    [],
  );
  expect([...split]).toEqual([4, 3]);
  const joined = new Uint8Array([2, 3]);
  refinePanels(touching, [{ firstFace: 0, endFace: 2 }], frame, joined, []);
  expect(joined[0]).toBe(joined[1]);
});
