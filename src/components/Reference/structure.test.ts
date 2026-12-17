// @vitest-environment node
import { expect, it } from "vitest";
import { createOpenSCAD } from "openscad-wasm";
import { structureGroups, bounds } from "./structure";
import { editStructure } from "./structureEdit";
import type { BandMesh } from "./band";

function boxes(...extents: number[][]): BandMesh {
  const vertices: number[] = [],
    faces: number[] = [];
  for (const [x, y, z, w, d, h] of extents) {
    const n = vertices.length / 3;
    for (let i = 0; i < 8; i++)
      vertices.push(
        x + (i & 1) * w,
        y + ((i >> 1) & 1) * d,
        z + ((i >> 2) & 1) * h,
      );
    for (const [a, b, c, d] of [
      [0, 2, 3, 1],
      [4, 5, 7, 6],
      [0, 1, 5, 4],
      [1, 3, 7, 5],
      [3, 2, 6, 7],
      [2, 0, 4, 6],
    ])
      faces.push(n + a, n + b, n + c, n + a, n + c, n + d);
  }
  return { vertices, faces, segmentLabels: Array(faces.length / 3).fill(0) };
}
it("keeps nested bed footprints and ambiguous floating bridges separate", async () => {
  const nested = boxes([0, 0, 0, 30, 20, 10], [3, 4, 0, 5, 5, 5]);
  expect(await structureGroups(nested, false)).toHaveLength(2);
  const bridge = boxes(
    [0, 0, 0, 10, 10, 10],
    [12, 0, 0, 10, 10, 10],
    [8, 3, 8, 6, 4, 5],
  );
  expect(await structureGroups(bridge, false)).toHaveLength(3);
});
it("attaches an overhang to one supporting print after rotating and rescaling", async () => {
  const mesh = boxes(
    [0, 0, 0, 10, 10, 10],
    [25, 0, 0, 10, 10, 10],
    [8, 3, 8, 6, 4, 5],
  );
  const sizes = async () =>
    (await structureGroups(mesh, false))
      .map((g) => g.faceIndices.length)
      .sort();
  expect(await sizes()).toEqual([12, 24]);
  for (let i = 0; i < mesh.vertices.length; i += 3) {
    const [x, y, z] = mesh.vertices.slice(i, i + 3);
    mesh.vertices[i] = 4 + 0.8 * x - 0.6 * y;
    mesh.vertices[i + 1] = 5 + 0.6 * x + 0.8 * y;
    mesh.vertices[i + 2] = z + 7;
  }
  expect(await sizes()).toEqual([12, 24]);
});
function stand(radius = 9.5): BandMesh {
  const vertices = [0, 0, 0],
    faces: number[] = [];
  const count = 96;
  for (const [r, z] of [
    [radius, 0],
    [10, 1],
    [10, 2],
    [2, 2],
    [2, 20],
  ]) {
    const n = vertices.length / 3;
    for (let i = 0; i < count; i++) {
      const a = ((i + 0.3) * 2 * Math.PI) / count;
      vertices.push(r * Math.cos(a), r * Math.sin(a), z);
      const j = n + i,
        k = n + ((i + 1) % count);
      if (n === 1) faces.push(0, k, j);
      else faces.push(j - count, k - count, k, k, j, j - count);
    }
  }
  return { vertices, faces, segmentLabels: Array(faces.length / 3).fill(0) };
}
it("requires a matching plinth and circular footprint, preserving the fixed seam", async () => {
  const mesh = stand();
  expect(await structureGroups(mesh, false)).toEqual([]);
  // The stem of a flared shape does not define a broad enough support ring.
  expect(await structureGroups(stand(6), true)).toEqual([]);
  expect(await structureGroups(boxes([0, 0, 0, 20, 20, 20]), true)).toEqual([]);
  expect((await structureGroups(mesh, true)).map((g) => g.kind)).toEqual([
    "plinth",
    "body",
  ]);
  await expect(
    editStructure(
      mesh,
      { mode: "piece", axis: 2, face: 0, delta: 0.05 },
      new Set(),
      async () => "",
    ),
  ).rejects.toThrow(/bed/);
});
it("limits OpenSCAD resizing to a visible, isolated piece", async () => {
  const mesh = boxes([0, 0, 0, 10, 8, 6], [25, 0, 0, 8, 8, 6]);
  const job = { mode: "piece", axis: 0, face: 0, delta: 0.25 } as const;
  await expect(
    editStructure(mesh, job, new Set([0]), async () => ""),
  ).rejects.toThrow(/hidden/);
  await expect(
    editStructure(mesh, { ...job, delta: 1 }, new Set(), async () => ""),
  ).rejects.toThrow(/5%/);
  const result = await editStructure(mesh, job, new Set(), async (src) => {
    const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
    return scad.renderToStl(src);
  });
  expect(
    bounds({ ...mesh, vertices: result.vertices }, result.faceIndices).size[0],
  ).toBeCloseTo(10.25);
  expect(result.vertices.slice(24)).toEqual(
    Float32Array.from(mesh.vertices.slice(24)),
  );
});

it("only includes upper faces directly under the crown, leaving the shoulder on the body", async () => {
  const mesh = boxes([-10, -8, 0, 20, 16, 30], [-4, -4, 26, 8, 8, 8]);
  // Connect a narrow tip to the main shell, alongside a high, wide ridge.
  const first = mesh.vertices.length / 3,
    face = mesh.faces.length / 3;
  (mesh.vertices as number[]).push(-1, 0, 29, 1, 0, 29, 0, 2, 29);
  (mesh.faces as number[]).push(
    4,
    first,
    first + 1,
    first,
    first + 1,
    first + 2,
  );
  const groups = await structureGroups(mesh, false);
  expect(groups.map((g) => g.kind)).toEqual(["cap", "body"]);
  expect(groups[0].faceIndices).toContain(face + 1);
  expect(groups[1].faceIndices).toContain(face);
});
