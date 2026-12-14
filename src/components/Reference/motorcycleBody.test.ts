import { expect, it } from "vitest";
import { bodyName, motorcycleBody } from "./motorcycleBody";
import { lateralMeasure } from "./motorcyclePlane";
import { axlePlane, fitOblique } from "./motorcyclePerspective";

const left = { x: 45, y: 105, r: 30 },
  right = { x: 195, y: 105, r: 30 };
const columns = 240;
const silhouette = new Uint8Array(columns * 150);
const view = { silhouette, columns, numbers: new Uint8Array(silhouette.length) };
function patch(x: number, width: number, y: number, height: number, dip = 0) {
  return Array.from({ length: width * height }, (_, i) => ({
    x: x + (i % width),
    y: y + Math.floor(i / width) + Math.round(dip * Math.sin((Math.PI * (i % width)) / width)),
  }));
}
const saddle = patch(106, 65, 40, 16, 9),
  tank = patch(86, 29, 38, 22),
  flank = patch(83, 34, 52, 10),
  rear = patch(151, 40, 55, 17);
for (const p of [...saddle, ...patch(70, 45, 22, 12), ...patch(171, 34, 37, 12)])
  silhouette[p.y * columns + p.x] = 1;
const regions = new Map([
  [41, saddle],
  [38, tank],
  [26, flank],
  [10, rear],
]);
const depth = (id: number): [number, number] => (id === 41 || id === 38 ? [0, 0.06] : [0.06, 0.09]);

it("separates a recessed saddle, tank shell and offset panels using the full cross section", () => {
  const roles = motorcycleBody(view, regions, left, right, depth);
  expect([...roles]).toEqual([
    [41, 3],
    [38, 4],
    [26, 5],
    [10, 6],
  ]);
  expect(bodyName(roles.get(41)!, "油箱", true)).toBe("座垫");
  expect(bodyName(4, "seat", false)).toBe("Tank cover");
  expect(bodyName(5, "座垫", true)).toBe("油箱侧板");
  expect(bodyName(6, "排气消声器", true)).toBeUndefined();
  const mirrored = new Map([...regions].map(([id, points]) => [id, points.map((p) => ({ ...p, x: 239 - p.x }))]));
  const flip = { ...view, silhouette: silhouette.map((_, i) => silhouette[i + 239 - 2 * (i % 240)]) };
  expect(motorcycleBody(flip, mirrored, { ...right, x: 194 }, { ...left, x: 44 }, depth)).toEqual(roles);
});

it("withholds structural names when the top is flat, missing depth or ambiguous", () => {
  const flat = new Map(regions).set(41, patch(106, 65, 44, 16));
  for (const group of [flat, new Map(regions).set(38, saddle)]) {
    expect(motorcycleBody(view, group, left, right, depth).size).toBe(0);
  }
  expect(motorcycleBody(view, regions, left, right, () => undefined).size).toBe(0);
});

it("uses the opposed split plane through camera yaw, not a nearby outer wall", () => {
  const mesh = {
    vertices: Float32Array.from([-5, 0, 0, 5, 0, 0, 0, 0, 6, 0, 3, 0, 2, 3, 0, 0, 4, 2]),
    faces: Uint32Array.from([0, 1, 2, 2, 1, 0, 3, 4, 5]),
  };
  for (const yaw of [-0.2, 0, 0.2]) {
    const span = lateralMeasure(mesh, [0, 0.1, 0], 10, [Math.sin(yaw), Math.cos(yaw), 0], 1);
    const [a, b] = span([2])!;
    expect(Math.min(Math.abs(a), Math.abs(b))).toBeCloseTo(3);
    expect(Math.max(Math.abs(a), Math.abs(b))).toBeCloseTo(4);
    expect(span([])).toBeUndefined();
  }
});

it("anchors both wheels and applies the nearer wheel's local scale to vertical offsets", () => {
  const plane = axlePlane(
    [left, right],
    [
      { x: 100, y: 200, r: 60 },
      { x: 300, y: 180, r: 30 },
    ],
  );
  expect(plane(45, 105)).toEqual([100, 200]);
  expect(plane(195, 105)).toEqual([300, 180]);
  expect(plane(45, 75)).toEqual([100, 140]);
  expect(plane(195, 75)).toEqual([300, 150]);
  expect(plane(120, 105)[0]).toBeCloseTo(100 + (200 * 2) / 3);
});

it("does not fit skew to a uniform photo", () => {
  const photo = { width: 240, height: 150, data: new Uint8ClampedArray(240 * 150 * 4).fill(255) };
  const fit = fitOblique(view, [left, right], [left, right], photo);
  expect(fit(135, 64)).toEqual([135, 64]);
});

it("fits a skewed silhouette even when its edges fall between alternate scan lines", () => {
  const mask = new Uint8Array(silhouette.length);
  const photo = { width: 240, height: 150, data: new Uint8ClampedArray(240 * 150 * 4).fill(255) };
  for (const { x, y } of patch(82, 61, 24, 41)) {
    mask[y * columns + x] = 1;
    const k = 4 * (y * columns + Math.round(x + 0.2 * (left.y - y)));
    photo.data.fill(0, k, k + 3);
  }
  const fit = fitOblique({ ...view, silhouette: mask }, [left, right], [left, right], photo);
  expect(fit(100, 25)[0]).toBeCloseTo(116, -1);
  expect(fit(45, 105)).toEqual([45, 105]);
});

it("excludes forward fork guards and low frame trim from tank panels", () => {
  const withTrim = new Map(regions).set(25, patch(65, 44, 50, 10)).set(28, patch(91, 30, 64, 10));
  const roles = motorcycleBody(view, withTrim, left, right, depth);
  expect(roles.has(25)).toBe(false);
  expect(roles.has(28)).toBe(false);
});

it("corrects a lower engine cover label only on an identified tank flank", () => {
  expect(bodyName(5, "发动机侧盖", true)).toBe("油箱侧板");
  expect(bodyName(5, "engine side cover", false)).toBe("Tank side panel");
  for (const role of [0, 3, 4, 6]) expect(bodyName(role, "发动机侧盖", true)).toBeUndefined();
});
