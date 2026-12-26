import { OrthographicCamera, Vector2 } from "three";
import { expect, it } from "vitest";
import { projectionFrame, hitFrame, rotationDelta } from "./projectionFrame";
import type { Params } from "./projection";

const camera = new OrthographicCamera(-100, 100, 100, -100);
const params: Params = {
  mode: "local", anchor: [0, 0, 0], right: [1, 0, 0], up: [0, 1, 0],
  widthMm: 100, rotationDeg: 0, mirror: false, colorLimit: 8,
};

it("separates the rotation knob, scale corners and movable interior after a quarter turn", () => {
  const frame = projectionFrame(camera, { ...params, rotationDeg: 90 }, 2, 200, 200);
  expect(hitFrame(frame, new Vector2(75, 50))?.mode).toBe("scale");
  expect(hitFrame(frame, new Vector2(47, 100))?.mode).toBe("rotate");
  expect(hitFrame(frame, new Vector2(109, 129))?.mode).toBe("move");
  expect(hitFrame(frame, new Vector2(134, 100))).toBeUndefined();
});

it("rotates in the image plane even when the camera foreshortens the right axis", () => {
  const frame = projectionFrame(camera, { ...params, right: [0.5, 0, Math.sqrt(.75)] }, 1, 200, 200);
  expect(rotationDelta(frame, new Vector2(100, 50), new Vector2(125, 50))).toBeCloseTo(-45);
  expect(rotationDelta(frame, new Vector2(100, 50), new Vector2(50, 100))).toBeCloseTo(90);
});
