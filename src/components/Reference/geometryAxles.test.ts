import { expect, it } from "vitest";
import { axleRegistration, findAxles } from "./geometryAxles";
import type { GeometryClass } from "./geometryClasses";

const width = 240,
  height = 144;
const numbers = new Uint8Array(width * height);
const silhouette = Uint8Array.from(numbers, (_, i) => {
  const x = i % width,
    y = Math.floor(i / width);
  if (x >= 42 && x <= 49 && y >= 28 && y <= 107) numbers[i] = 7;
  if (x >= 154 && x <= 196 && y >= 100 && y <= 106) numbers[i] = 4;
  if (x >= 53 && x <= 62 && y >= 96 && y <= 108) numbers[i] = 9;
  const body = x > 32 && x < 111 && y > 18 && y < 61;
  return +(!!numbers[i] || body || [45, 193].some((cx) => Math.hypot(x - cx, y - 103) < 32));
});
const view = { numbers, columns: width, silhouette };
function photo(mirror = false) {
  const data = new Uint8ClampedArray(width * height * 4).fill(255);
  silhouette.forEach((v, i) => {
    const j = mirror ? i + width - 1 - 2 * (i % width) : i;
    if (v) data.fill(0, 4 * j, 4 * j + 3);
  });
  return { view: "oblique", pixels: { width, height, data } };
}
const region = (id: number, name: string, x: number, y: number): GeometryClass => ({
  numbers: [id],
  name,
  members: [],
  evidence: { image: 2, point: [x / width, y / height] },
});

it("maps original photo slots to request order and skips rear and mirrored photos", () => {
  const refs = [photo(true), photo(), { ...photo(), view: "back" }];
  const reg = axleRegistration(view, refs, [2, 1, 0])!;
  expect(reg.hints.map(([slot, id, , , shape]) => [slot, id, shape]).sort()).toEqual([
    [2, 4, 2],
    [2, 7, 1],
    [2, 9, 0],
  ]);
  expect(reg.matches(region(7, "前叉", 45, 51))).toBe(true);
  expect(reg.matches(region(7, "前叉", 194, 103))).toBe(false);
  expect(reg.matches(region(7, "前轮毂", 45, 103))).toBe(false);
  expect(reg.matches(region(4, "rear hub", 193, 103))).toBe(false);
  expect(reg.matches(region(4, "后摇臂", 168, 103))).toBe(true);
  expect(reg.matches(region(9, "hub", 59, 103))).toBe(true);
});

it("withholds alignment for one wheel, blank photos and symmetric silhouettes", () => {
  const one = (i: number) => Math.hypot((i % width) - 45, Math.floor(i / width) - 103) < 32;
  expect(findAxles(width, height, one)).toBeUndefined();
  const blank = photo();
  blank.pixels.data.fill(255);
  expect(axleRegistration(view, [blank], [0])?.hints).toEqual([]);
  const symmetric = Uint8Array.from(silhouette, (_, i) => +(one(i) || one(i - 150)));
  expect(axleRegistration({ ...view, silhouette: symmetric }, [photo()], [0])?.hints).toEqual([]);
});

it("does not turn a centered disk or a stray pixel into a suspension member", () => {
  const disk = Uint8Array.from(numbers, (_, i) =>
    Math.hypot((i % width) - 193, Math.floor(i / width) - 103) < 27 || i === 103 * width + 155 ? 12 : 0,
  );
  const reg = axleRegistration({ ...view, numbers: disk }, [photo()], [0])!;
  expect(reg.hints[0][4]).toBe(0);
});

it("corrects matching hubs only with paired supports and an aligned photo", () => {
  const reg = axleRegistration(view, [photo(), photo()], [1])!;
  const fork = region(7, "前轮毂", 45, 103),
    arm = region(4, "rear wheel hub", 169, 103);
  expect(reg.correct(fork, true)).toMatchObject({ name: "前叉", originalName: "前轮毂" });
  expect(reg.correct(arm, false)).toMatchObject({ name: "Rear swingarm", originalName: "rear wheel hub" });
  expect(reg.matches(reg.correct(region(4, "后轮毂", 45, 60), true))).toBe(false);
  expect(reg.correct({ ...fork, name: "后轮毂" }, true).originalName).toBeUndefined();
  const single = axleRegistration(
    { ...view, numbers: numbers.map((n) => (n === 4 ? 0 : n)) },
    [photo(), photo()],
    [1],
  )!;
  expect(single.correct(fork, true)).toBe(fork);
  expect(axleRegistration(view, [photo(), photo(true)], [1])!.correct(fork, true)).toBe(fork);
  expect(reg.matches(region(7, "尾灯", 45, 73))).toBe(false);
});

it("rejects far-end observations by geometry even when the name is plausible", () => {
  const refs = [{ ...photo(), view: "front" }, { ...photo(), view: "back" }, photo()];
  const reg = axleRegistration(view, refs, [2, 1, 0])!;
  expect(reg.matches(region(7, "panel", 45, 51))).toBe(false);
  expect(reg.matches(region(4, "panel", 45, 51))).toBe(true);
  const rear = region(4, "panel", 45, 51);
  rear.evidence.image = 1;
  expect(reg.matches(rear)).toBe(false);
  expect(reg.endDirection(0)).toBe(-1);
  expect(reg.endDirection(1)).toBe(1);
  expect(reg.endDirection(2)).toBeUndefined();
});

it("distinguishes a high cowl from the fender above the front tire", () => {
  const mask = numbers.map(
    (v, i) => v || (i % width > 60 && i % width < 73 && i / width > 20 && i / width < 32 ? 13 : 0),
  );
  const reg = axleRegistration({ ...view, numbers: mask }, [photo(), photo()], [1])!;
  expect(reg.matches(region(13, "前挡泥板", 65, 25))).toBe(false);
  expect(reg.matches(region(13, "cowl", 65, 25))).toBe(true);
});
