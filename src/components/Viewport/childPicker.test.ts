import { Triangle, Vector3 } from "three";
import { expect, it } from "vitest";
import { childPicker } from "./childPicker";

it("indexes only siblings, keeps the first shared-edge ID, and notices another split", () => {
  let visited = 0;
  const ids = Array.from({ length: 512 }, (_, i) => 511 - i);
  const fill = (tri: Triangle, i: number) => {
    visited++;
    tri.a.set(i, 0, 0);
    tri.b.set(i + 1, 0, 0);
    tri.c.set(i, 1, 0);
  };
  const pick = childPicker(ids, fill);
  for (let i = 0; i < 60; i++) {
    const x = (i * 37) % 511;
    expect(pick(new Vector3(x + 0.25, 0.2, 0.001))).toBe(x);
    expect(pick(new Vector3(x + 1, 0, 0))).toBe(x + 1);
  }
  expect(visited).toBeLessThan(512 * 16);
  ids.push(512);
  expect(pick(new Vector3(512.3, 0.2, 0))).toBe(512);
});
