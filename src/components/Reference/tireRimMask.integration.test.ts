// @vitest-environment node
import { createOpenSCAD } from "openscad-wasm";
import { expect, it, vi } from "vitest";
import { tireBandsFromGeometry, tireRimFacesFromGeometry } from "./referenceTires";
import { buildTireRimMask } from "./tireRimMask";

async function renderInOpenSCAD(source: string) {
  const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
  return scad.renderToStl(source);
}

const spacing = 85 / 24;

function wheelPair(brokenCrease = false) {
  const vertices: number[] = [], faces: number[] = [];
  const ranges = [];
  const strips: number[][] = Array.from({ length: 8 }, () => []);
  const sectors = 32;
  for (const [wheel, radius] of [22, 26].entries()) {
    const firstFace = faces.length / 3;
    for (const side of [-1, 1]) {
      const start = vertices.length / 3;
      const profile = [0.2, 0.32, 0.4, 0.5, 0.59, 0.68, 0.77, 0.81, 1];
      for (const r of profile) {
        for (let i = 0; i < sectors; i++) {
          const theta = (2 * Math.PI * (i + 0.5)) / sectors;
          const depth = r >= 0.77 || (brokenCrease && wheel === 1) ? 0.31 : 0.08;
          vertices.push(
            13 + side * radius * depth,
            85 * wheel + radius * r * Math.cos(theta),
            -19 + radius * r * Math.sin(theta),
          );
        }
      }
      for (let ring = 0; ring < profile.length - 1; ring++) {
        for (let i = 0; i < sectors; i++) {
          const a = start + ring * sectors + i;
          const b = start + ring * sectors + (i + 1) % sectors;
          strips[ring].push(faces.length / 3, faces.length / 3 + 1);
          faces.push(...(side > 0
            ? [a, a + sectors, b, b, a + sectors, b + sectors]
            : [a, b, a + sectors, b, b + sectors, a + sectors]));
        }
      }
    }
    // Its three vertices lie in the annulus, but the triangle spans the centre.
    const start = vertices.length / 3;
    const radial = 0.59 * radius;
    for (const theta of [0, 2 * Math.PI / 3, 4 * Math.PI / 3]) {
      vertices.push(13, 85 * wheel + radial * Math.cos(theta), -19 + radial * Math.sin(theta));
    }
    faces.push(start, start + 1, start + 2);
    ranges.push({ firstFace, endFace: faces.length / 3 });
  }
  return { mesh: { vertices, faces }, ranges, strips };
}

it("clips both measured wheels with real OpenSCAD while preserving the default and source mesh", async () => {
  const { mesh, ranges, strips } = wheelPair();
  const source = structuredClone(mesh);
  const render = vi.fn(renderInOpenSCAD);
  const baseline = tireBandsFromGeometry(mesh, ranges, 0.82, spacing, true)!;
  expect(baseline.faces).toEqual([...strips[6], ...strips[7]].sort((a, b) => a - b));
  expect(await tireRimFacesFromGeometry(mesh, ranges, 0.82, spacing, 0.5, render))
    .toEqual(baseline.rimFaces);
  expect(render).not.toHaveBeenCalled();
  for (const [ratio, rings] of [[0.4, [1, 2, 3, 4]], [0.7, [4]]] as const) {
    const result = await tireRimFacesFromGeometry(mesh, ranges, 0.82, spacing, ratio, render);
    expect(result).toEqual(rings.flatMap(i => strips[i]).sort((a, b) => a - b));
  }
  expect(render).toHaveBeenCalledTimes(4);
  expect(new Set(render.mock.calls.map(([scad]) => scad)).size).toBe(4);
  expect(mesh).toEqual(source);
}, 20_000);

it("returns null for an invalid ratio, unconfirmed crease or failed OpenSCAD output", async () => {
  const { mesh, ranges } = wheelPair();
  const reject = vi.fn(async () => { throw Error("render failed"); });
  expect(await tireRimFacesFromGeometry(mesh, ranges, 0.82, spacing, 0.71, reject)).toBeNull();
  const noCrease = wheelPair(true);
  expect(await tireRimFacesFromGeometry(noCrease.mesh, noCrease.ranges, 0.82, spacing, 0.4, reject)).toBeNull();
  expect(reject).not.toHaveBeenCalled();
  expect(await tireRimFacesFromGeometry(mesh, ranges, 0.82, spacing, 0.4, reject)).toBeNull();
  expect(reject).toHaveBeenCalledOnce();
  const filled = await renderInOpenSCAD("cylinder(h=100, r=50, center=true);");
  expect(await tireRimFacesFromGeometry(mesh, ranges, 0.82, spacing, 0.4, async () => filled)).toBeNull();
}, 20_000);

it("uses the two distinct cap sections of the same OpenSCAD solid", async () => {
  const [back, front] = await buildTireRimMask(
    25, [{ inner: 10, outer: 17 }, { inner: 10.5, outer: 17.5 }], renderInOpenSCAD,
  );
  const face: [number, number][] = [[10.25, 0], [11, 0.3], [11, -0.3]];
  expect(back(Math.hypot(11, 0.3), face)).toBe(true);
  expect(front(Math.hypot(11, 0.3), face)).toBe(false);
}, 20_000);
