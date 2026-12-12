// @vitest-environment node
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createOpenSCAD } from "openscad-wasm";
import { describe, expect, it } from "vitest";
import { fitBand, type BandMesh } from "./band";
import { editCircularRim } from "./rimEdit";

const realCup = process.env.CYM_RIM_FIXTURE;
const frame = fitBand([
  [32, 0, 50], [0, 32, 50], [-32, 0, 50], [31.84, 0, 48],
]);

function cup(): BandMesh {
  if (realCup) {
    const { vertices, faces } = JSON.parse(readFileSync(realCup, "utf8"));
    return { vertices: vertices.flat(), faces: faces.flat(), segmentLabels: new Uint32Array(faces.length) };
  }
  const vertices: number[] = [], faces: number[] = [];
  const count = 32;
  for (let z = 40; z <= 50; z++) {
    for (const outer of [true, false]) {
      for (let i = 0; i < count; i++) {
        const theta = i * 2 * Math.PI / count;
        const radius = (outer ? 32 : 30) + (z - 50) * 0.08;
        vertices.push(radius * Math.cos(theta), radius * Math.sin(theta), z);
      }
    }
  }
  const quad = (a: number, b: number, c: number, d: number) => {
    faces.push(a, b, c, b, d, c);
  };
  for (let i = 0; i < count; i++) {
    const j = (i + 1) % count;
    for (let z = 0; z < 10; z++) {
      const start = z * 2 * count, next = start + 2 * count;
      quad(start + i, start + j, next + i, next + j);
      quad(start + count + j, start + count + i, next + count + j, next + count + i);
    }
    const top = 20 * count;
    quad(top + i, top + j, top + count + i, top + count + j);
  }
  return { vertices, faces, segmentLabels: new Array(faces.length / 3).fill(0) };
}

const template = () => createOpenSCAD({ print: () => {}, printErr: () => {} });
const measurements = (vertices: ArrayLike<number>) => {
  let top = -Infinity;
  for (let i = 2; i < vertices.length; i += 3) top = Math.max(top, vertices[i]);
  let inner = Infinity, outer = 0;
  for (let i = 0; i < vertices.length; i += 3) {
    if (Math.abs(vertices[i + 2] - top) > 0.01) continue;
    const radius = Math.hypot(vertices[i], vertices[i + 1]);
    inner = Math.min(inner, radius);
    outer = Math.max(outer, radius);
  }
  return [top, outer - inner];
};

describe("OpenSCAD local rim edit", () => {
  it.each([
    { heightDelta: 1.75, thicknessDelta: 0, expected: [51.75, 2] },
    { heightDelta: 0, thicknessDelta: 0.8, expected: [50, 2.8] },
  ])("changes real mesh dimensions and labels only the recomputed rim", async ({ heightDelta, thicknessDelta, expected }) => {
    const mesh = cup();
    mesh.segmentLabels ??= new Uint32Array(mesh.faces.length / 3);
    const scad = await template();
    const result = await editCircularRim(mesh, frame, { heightDelta, thicknessDelta, depth: 5 }, new Set(), scad.renderToStl);
    const actual = measurements(result.vertices);
    expect(actual[0]).toBeCloseTo(expected[0], 2);
    expect(actual[1]).toBeCloseTo(expected[1], 2);

    const candidates = new Set(result.faceIndices);
    let desiredArea = 0, selectedArea = 0, intersectionArea = 0;
    for (let face = 0; face < mesh.faces.length / 3; face++) {
      const indices = Array.from(mesh.faces.slice(face * 3, face * 3 + 3), i => i * 3);
      const [a, b, c] = indices.map(i => result.vertices.slice(i, i + 3));
      const ab = b.map((x, i) => x - a[i]), ac = c.map((x, i) => x - a[i]);
      const area = Math.hypot(ab[1] * ac[2] - ab[2] * ac[1], ab[2] * ac[0] - ab[0] * ac[2], ab[0] * ac[1] - ab[1] * ac[0]) / 2;
      const desired = (a[2] + b[2] + c[2]) / 3 >= actual[0] - 5;
      const selected = candidates.has(face);
      if (desired) desiredArea += area;
      if (selected) selectedArea += area;
      if (desired && selected) intersectionArea += area;
    }
    expect(intersectionArea / (desiredArea + selectedArea - intersectionArea)).toBeGreaterThan(0.8);
    const output = process.env.CYM_RIM_EVIDENCE;
    if (output) {
      const moves = [];
      for (let i = 0; i < mesh.vertices.length; i += 3) {
        const position = Array.from(result.vertices.slice(i, i + 3));
        if (position.some((value, j) => value !== mesh.vertices[i + j])) {
          moves.push({ vertex: i / 3, position });
        }
      }
      writeFileSync(join(output, heightDelta ? "height.json" : "thickness.json"), JSON.stringify({
        moves,
        region: { name: "杯口沿", faceIndices: result.faceIndices },
        measurements: { original: measurements(mesh.vertices), edited: actual, expected },
        areaIoU: intersectionArea / (desiredArea + selectedArea - intersectionArea),
      }));
    }
    for (let i = 0; i < mesh.vertices.length; i += 3) {
      if (mesh.vertices[i + 2] <= 44) {
        expect(Array.from(result.vertices.slice(i, i + 3))).toEqual(Array.from(mesh.vertices.slice(i, i + 3), Math.fround));
      }
    }
  }, 20_000);

  it("refits the rim centre when the picks land inside the top face", async () => {
    const mesh = cup();
    const approximate = fitBand([
      [31.2, 0, 50], [0, 30.5, 50], [-31.6, 0, 50], [31.84, 0, 48],
    ]);
    const scad = await template();
    const edited = await editCircularRim(mesh, approximate,
      { depth: 5, heightDelta: 1, thicknessDelta: -0.5 }, new Set(), scad.renderToStl);
    const [height, thickness] = measurements(edited.vertices);
    expect(height).toBeCloseTo(51, 2);
    expect(thickness).toBeCloseTo(1.5, 2);
  }, 20_000);

  it("rejects changing a hidden wall connected to the lip", async () => {
    const mesh = cup();
    mesh.segmentLabels ??= new Uint32Array(mesh.faces.length / 3);
    const topFace = Array.from({ length: mesh.faces.length / 3 }, (_, face) => face)
      .find((face) => Array.from(mesh.faces.slice(face * 3, face * 3 + 3)).every((vertex) => mesh.vertices[3 * vertex + 2] === 50))!;
    mesh.segmentLabels[topFace] = 7;
    const scad = await template();
    await expect(editCircularRim(mesh, frame, { heightDelta: 1, thicknessDelta: 0, depth: 5 }, new Set([7]), scad.renderToStl))
      .rejects.toThrow(/hidden/i);
  }, 20_000);
});
