import { describe, expect, it } from "vitest";
import { proposeSemanticReliefs } from "./semanticReliefGeometry";

const mesh = {
  vertices: [
    0, 0, 0,  2, 0, 0,  0, 2, 0,  2, 2, 0,
    2, 0, 1,  0, 0, 1,  1, 0, 2,  2, 2, 1,
  ],
  faces: [
    0, 1, 2,  1, 3, 2, // The broad base
    1, 0, 4,  0, 5, 4, // The raised side, joined across the shared diagonal
    4, 5, 6,  1, 4, 7, // A fully hidden face and a protected face
  ],
};

const width = 32;
const height = 24;

function frame() {
  const firstHit = new Int32Array(width * height).fill(-1);
  for (let y = 1; y < 10; y++) {
    for (let x = 2; x < 28; x++) firstHit[y * width + x] = x < 15 ? 0 : 1;
  }
  for (let y = 12; y < 20; y++) {
    for (let x = 4; x < 15; x++) firstHit[y * width + x] = x < 10 ? 2 : 3;
    for (let x = 15; x < 18; x++) firstHit[y * width + x] = 5;
  }
  return { width, height, firstHit };
}

describe("proposeSemanticReliefs", () => {
  it("retains the original IDs of a visible crease-bounded patch and its screen footprint", async () => {
    const raster = frame();
    const actual = await proposeSemanticReliefs(mesh, [4, 0, 3, 2, 1], raster);
    expect(actual).toHaveLength(1);
    const [patch] = actual;
    expect(patch.faceIndices).toEqual([2, 3]);
    expect(patch.bbox).toEqual([4 / width, 12 / height, 15 / width, 20 / height]);
    expect(patch.polygon.length).toBeGreaterThanOrEqual(3);
    expect(patch.pixels).toBe(88);
    expect(patch.angles.length).toBeGreaterThan(1);
    const [x, y] = patch.point;
    expect(patch.faceIndices).toContain(raster.firstHit[Math.floor(y * height) * width + Math.floor(x * width)]);
  });

  it("keeps separate regions when an occluder splits their continuous surface", async () => {
    const raster = frame();
    for (let i = 0; i < raster.firstHit.length; i++) {
      if (raster.firstHit[i] === 3) raster.firstHit[i] = i % width < 12 ? 5 : 4;
    }
    const actual = await proposeSemanticReliefs(mesh, [0, 1, 2, 3, 4], raster);
    expect(actual.map(candidate => candidate.faceIndices)).toEqual([[2], [4]]);
  });

  it("can connect adjacent pixels across a subpixel triangle without selecting that triangle", async () => {
    const raster = frame();
    for (let i = 0; i < raster.firstHit.length; i++) {
      if (raster.firstHit[i] === 3) raster.firstHit[i] = 4;
    }
    const actual = await proposeSemanticReliefs(mesh, [0, 1, 2, 3, 4], raster);
    expect(actual.map(candidate => candidate.faceIndices)).toEqual([[2, 4]]);
  });

  it("does not cross a shared edge with a third, protected incident face", async () => {
    const raster = frame();
    const nonManifold = { ...mesh, faces: [...mesh.faces, 0, 4, 7] };
    const actual = await proposeSemanticReliefs(nonManifold, [0, 1, 2, 3, 4], raster);
    expect(actual.map(candidate => candidate.faceIndices)).toEqual([[2], [3]]);
  });

  it("returns the same ranked proposals for the unsigned background sentinel", async () => {
    const raster = frame();
    const expected = await proposeSemanticReliefs(mesh, [0, 1, 2, 3], raster, { cap: 1 });
    const actual = await proposeSemanticReliefs(mesh, Uint32Array.of(3, 2, 1, 0), {
      ...raster, firstHit: Uint32Array.from(raster.firstHit),
    }, { cap: 1 });
    expect(actual).toEqual(expected);
    expect(actual[0].id).toBe(1);
  });

  it("refuses work after cancellation and ignores malformed raster dimensions", async () => {
    const raster = frame();
    await expect(proposeSemanticReliefs(mesh, [0], raster, { active: () => false }))
      .rejects.toMatchObject({ name: "AbortError" });
    await expect(proposeSemanticReliefs(mesh, [0], { ...raster, width: width + 1 }))
      .resolves.toEqual([]);
  });
});

it("measures an inset wall against its visible rim after rotating the mesh", async () => {
  const recess = {
    vertices: [
      0, 0, 2,  0, 4, 2,  4, 0, 2,  4, 4, 2,
      0, 0, 0,  0, 4, 0,
    ],
    faces: [0, 2, 1,  1, 2, 3,  1, 5, 0,  0, 5, 4],
  };
  const firstHit = new Int32Array(width * height).fill(-1);
  for (let y = 3; y < 21; y++) {
    for (let x = 14; x < 30; x++) firstHit[y * width + x] = y < 12 ? 0 : 1;
    for (let x = 6; x < 14; x++) firstHit[y * width + x] = y < 12 ? 2 : 3;
  }
  const rotated = { ...recess, vertices: recess.vertices.map((_, i, xyz) => xyz[i - i % 3 + (i + 1) % 3]) };
  const reversed = { ...recess, faces: [0, 1, 2,  1, 3, 2,  1, 0, 5,  0, 4, 5] };
  const views = [
    [recess, [0, 0, 1]], [rotated, [0, 1, 0]], [reversed, [0, 0, 1]],
  ] as const;
  for (const [model, axis] of views) {
    const towardCamera: [number, number, number] = [...axis];
    const [wall] = await proposeSemanticReliefs(model, [0, 1, 2, 3], { width, height, firstHit, towardCamera });
    expect(wall.faceIndices).toEqual([2, 3]);
    expect(wall.surface?.rimAlignment).toBeCloseTo(0);
    expect(wall.surface?.insetFraction).toBeGreaterThan(.1);
  }
});
