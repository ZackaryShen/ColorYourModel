import { Ray, Vector3 } from "three";
import { expect, it } from "vitest";
import { findRecessWallFaces, prepareVisibleCavitySide, requestedCavitySides, requestsCavityRear } from "./semanticReliefCavity";

function chamber() {
  const vertices = [
    -5, 0, 0, 5, 0, 0, 5, 0, 4, -5, 0, 4,
    -5, -4, 0, -5, -4, 4, 5, -4, 0, 5, -4, 4,
    -7, 0, 0, -7, 0, 4, -7, -4, 0, -7, -4, 4,
  ];
  const faces = [
    0, 1, 2, 0, 2, 3,
    0, 3, 5, 0, 5, 4,
    1, 6, 7, 1, 7, 2,
    8, 9, 11, 8, 11, 10,
  ];
  const raycast = (ray: Ray) => {
    let closest: { face: number; distance: number } | null = null;
    for (let face = 0; face < faces.length / 3; face++) {
      const [a, b, c] = faces.slice(3 * face, 3 * face + 3)
        .map(index => new Vector3().fromArray(vertices, 3 * index));
      const hit = ray.intersectTriangle(a, b, c, false, new Vector3());
      if (!hit) continue;
      const distance = hit.distanceTo(ray.origin);
      if (!closest || distance < closest.distance) closest = { face, distance };
    }
    return closest;
  };
  return { vertices, faces, raycast };
}

it("separates the two actual side walls from a visible rear seed and ignores an exterior rib", async () => {
  expect(await findRecessWallFaces(chamber(), {
    ownerFaces: [0, 1, 2, 3, 4, 5, 6, 7], rearSeed: [0], up: [0, 0, 1],
  })).toMatchObject({ left: [2, 3], right: [4, 5], rear: [0, 1] });
});

it("does not infer a wall past an intervening protected surface", async () => {
  expect(await findRecessWallFaces(chamber(), {
    ownerFaces: [0, 1, 4, 5, 6, 7], rearSeed: [0], up: [0, 0, 1],
  })).toBeNull();
});


it("returns only cohesive visible original faces and rejects disconnected grazing hits", () => {
  const width = 80, height = 60;
  const firstHit = new Int32Array(width * height).fill(-1);
  for (let y = 15; y < 43; y++) for (let x = 32; x < 40; x++) firstHit[y * width + x] = x < 36 ? 0 : 1;
  for (let y = 4; y < 48; y += 2) firstHit[y * width + 18] = 2;
  const raster = { width, height, firstHit };
  expect(prepareVisibleCavitySide([0, 1, 3], raster, 100)?.faceIndices).toEqual([0, 1]);
  expect(prepareVisibleCavitySide([2, 3], raster, 101)).toBeNull();
});


it("only opts in for named cavity sides and ignores excluded sides", () => {
  expect(requestedCavitySides("只识别凹腔右侧内壁，排除左侧内壁")).toEqual(["right"]);
  expect(requestedCavitySides("盒盖大凹腔的内壁，不包括右侧内壁")).toEqual([]);
  expect(requestedCavitySides("仅选择左右内壁")).toEqual(["left", "right"]);
  expect(requestedCavitySides("Select the right inner wall of the cavity")).toEqual(["right"]);
  expect(requestedCavitySides("选择黄色盒盖前方右侧，保留凹腔底面")).toEqual([]);
});


it("only asks for the rear wall when it is affirmatively named", () => {
  expect(requestsCavityRear("找凹腔内壁，避免后内壁")).toBe(false);
  expect(requestsCavityRear("Select the left inner wall and avoid the rear inner wall")).toBe(false);
  expect(requestsCavityRear("凹腔后内壁，排除其他侧壁")).toBe(true);
  expect(requestsCavityRear("Select the inner wall at the rear of the recess")).toBe(true);
});
