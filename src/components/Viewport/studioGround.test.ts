import { expect, it } from "vitest";
import { studioGround } from "./studioGround";

it("places the grid under a translated Z-up model and anchors the shadow near the feet", () => {
  const ground = studioGround({ min: [100, 50, -12], max: [120, 80, 90] },
    [101, 55, -12, 109, 67, -12, 120, 80, 90, 100, 50, 90]);
  expect(ground.center[0]).toBe(110);
  expect(ground.center[1]).toBeLessThan(-12);
  expect(ground.center[2]).toBe(-65);
  expect(ground.contact).toEqual([-5, -4]);
  expect(ground.radius[0]).toBeLessThan(10);
});

it("keeps finite shader scales for a vanishing footprint", () => {
  const ground = studioGround({ min: [0, 0, 0], max: [0, 0, 0] }, []);
  expect(ground.size).toBeGreaterThan(0);
  expect(Math.min(...ground.radius)).toBeGreaterThan(0);
});
