// @vitest-environment node
import type { SemanticCandidate } from "./semanticReference";
import { createOpenSCAD } from "openscad-wasm";
import { expect, it, vi } from "vitest";
import { tireBandsFromGeometry, tireRimFacesFromGeometry, fitWheelPrior, bindWheelPrior, refreshWheelPrior } from "./referenceTires";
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


it("uses the revolved mask on the initial fit even without a side photo and preserves whole faces", async () => {
  const { mesh, ranges, strips } = wheelPair();
  const render = vi.fn(renderInOpenSCAD);
  const prior = await fitWheelPrior(mesh, ranges, null, render);
  expect(prior).toHaveLength(2);
  expect(render).toHaveBeenCalledTimes(2);
  const flat = (key: "rim" | "tread") => prior!.flatMap(p => p[key]);
  expect(flat("tread")).toEqual([...strips[6], ...strips[7]].sort((a, b) => a - b));
  expect(flat("rim")).toEqual([2, 3, 4].flatMap(i => strips[i]).sort((a, b) => a - b));
  const items: SemanticCandidate[] = ranges.map(({ firstFace, endFace }, i) => ({
    name: i ? "后轮" : "前轮轮胎", id: String(i), kind: "part", accepted: true, color: "#202020",
    evidence: { image: 1, point: [i ? 0.8 : 0.2, 0.65] }, partIds: [i + 1], contour: [], anchor: null,
    faceIndices: Array.from({ length: endFace - firstFace }, (_, j) => firstFace + j),
  }));
  const refined = bindWheelPrior(items, prior!, true)!;
  expect(refined.filter(c => c.name.includes("轮辋"))).toHaveLength(2);
  expect(refined.every(c => c.color === null && c.accepted)).toBe(true);
  expect(refined.flatMap(c => c.faceIndices).sort((a,b) => a-b)).toEqual(items.flatMap(c => c.faceIndices));
  expect(bindWheelPrior([items[0], { ...items[1], name: "后轮挡泥板" }], prior!, true)).toBeNull();
  expect(bindWheelPrior([items[0], { ...items[1], accepted: false }], prior!, true)).toBeNull();
  expect(bindWheelPrior([...items, { ...items[1], id: "detail", kind: "detail", faceIndices: [0] }], prior!, true)).toBeNull();
  const photo = { inner: 0.82, spacing, rimPoint: [0.3,0.5] as [number, number], rgb: [4,4,4], point: [0.1,0.3] as [number,number], slot: 0 };
  const narrower = await fitWheelPrior(mesh, ranges, photo, render, 0.7);
  expect(narrower!.flatMap(p => p.rim)).toEqual(strips[4]);
  expect(narrower!.flatMap(p => p.tread)).toEqual(flat("tread"));
  const changed = bindWheelPrior(items, narrower!, true)!;
  const checked = refined.map((c,i) => i ? c : { ...c, accepted: false });
  const refreshed = refreshWheelPrior(checked, changed);
  expect(refreshed[0].accepted).toBe(false);
  expect(refreshed.map(c => c.faceIndices)).toEqual(changed.map(c => c.faceIndices));
  expect(refreshWheelPrior(refreshed, refined)).toEqual(checked);
  // A disappearing radial web must not keep faces now assigned to the centre.
  const [a,b,...rest] = refined;
  const combined = [{ ...a, faceIndices: [...a.faceIndices, ...b.faceIndices] }, ...rest];
  expect(refreshWheelPrior(refined, combined)).toEqual(combined);
  expect(refreshWheelPrior(combined, refined)).toEqual(refined);
  expect(await fitWheelPrior(mesh, ranges, { ...photo, spacing: 10 }, render)).toBeNull();
  expect(await fitWheelPrior(mesh, ranges, { ...photo, rimPoint: null }, render)).toBeNull();
}, 20000);

it("rejects an incomplete pair or broken template without replacing CYM's initial selection", async () => {
  const broken = wheelPair(true);
  const reject = vi.fn(async () => { throw Error("unavailable"); });
  expect(await fitWheelPrior(broken.mesh, broken.ranges, null, reject)).toBeNull();
  expect(reject).not.toHaveBeenCalled();
  const {mesh, ranges} = wheelPair();
  expect(await fitWheelPrior(mesh, ranges, null, reject)).toBeNull();
  expect(reject).toHaveBeenCalledOnce();
});
