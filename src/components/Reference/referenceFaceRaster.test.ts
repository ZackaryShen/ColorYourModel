import { OrthographicCamera, Vector3 } from "three";
import { expect, it } from "vitest";
import * as raster from "./referenceFaceRaster";

it("uses the same projected coordinates at higher sampling density within the crop", () => {
  const camera = new OrthographicCamera(-4, 4, 4, -4, .1, 100);
  camera.position.z = 10;
  camera.zoom = 1.4;
  camera.updateProjectionMatrix();
  camera.updateMatrixWorld();
  const world = new Vector3(.25, -.5, 0);
  const original = world.clone().project(camera);
  const window = raster.refinedReferenceCamera(camera, 400, 400, [.35,.45,.68,.70]);
  const cropped = world.clone().project(window.camera);
  expect(window.width).toBeLessThan(400);
  expect(window.height).toBeLessThan(400);
  const full = window.camera.view!;
  expect(full.offsetX + (cropped.x + 1) * window.width / 2).toBeCloseTo((original.x + 1) * full.fullWidth / 2);
  expect(full.offsetY + (1 - cropped.y) * window.height / 2).toBeCloseTo((1 - original.y) * full.fullHeight / 2);
  expect(camera.view).toBeNull();
});
