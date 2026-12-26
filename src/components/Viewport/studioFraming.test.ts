import { expect, it } from "vitest";
import { Quaternion, Vector3 } from "three";
import { projectedSize, studioZoom } from "./studioFraming";

it("uses horizontal and vertical extents in screen space for a Z-up model", () => {
  const projection = projectedSize([-50, 0, 0, 50, 0, 30], new Vector3(0, 15, 0), new Quaternion());
  expect(projection).toMatchObject({ width: 100, height: 30 });
  expect(studioZoom(projection, 640, 480)).toBeCloseTo(4.16);
  expect(studioZoom(projection, 960, 780)).toBeCloseTo(6.24);
});

it("preserves clearance below a tall, asymmetric model and follows its rotation", () => {
  const vertices = [5, 0, -100, -5, 0, 80];
  const upright = projectedSize(vertices, new Vector3(), new Quaternion());
  // The 46 px toolbar needs clearance even on short canvases. The colour
  // dock sits outside the measured canvas and requires no extra margin.
  expect(studioZoom(upright, 640, 360) * 100).toBeLessThanOrEqual(128);
  const rotated = projectedSize(vertices, new Vector3(), new Quaternion().setFromAxisAngle(new Vector3(0, 0, 1), Math.PI / 2));
  expect(rotated.width).toBeCloseTo(180);
  expect(studioZoom(rotated, 960, 780) * 180).toBeCloseTo(624);
});
