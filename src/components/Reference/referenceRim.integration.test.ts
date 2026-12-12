// @vitest-environment node
import { readFileSync } from "node:fs";
import { createOpenSCAD } from "openscad-wasm";
import { expect, it } from "vitest";
import type { BandMesh } from "./band";
import { findReferenceRimBand } from "./referenceRim";

function vessel(square = false): BandMesh {
  const vertices: number[] = [];
  const faces: number[] = [];
  const n = 48;
  const levels = [0, 4, 8, 12, 13, 14, 15, 16, 17, 18, 19, 20];
  for (const z of levels) for (const r of [12, 10]) for (let i = 0; i < n; i++) {
    const angle = i * Math.PI * 2 / n;
    const x = Math.cos(angle), y = Math.sin(angle);
    const scale = square ? r / Math.max(Math.abs(x), Math.abs(y)) : r;
    vertices.push(x * scale, y * scale, z);
  }
  const bottom = vertices.length / 3;
  vertices.push(0, 0, 0);
  for (let i = 0; i < n; i++) {
    const j = (i + 1) % n;
    faces.push(bottom, j, i);
    for (let level = 0; level < levels.length - 1; level++) {
      const a = level * n * 2;
      const b = a + n * 2;
      faces.push(a + i, a + j, b + i, a + j, b + j, b + i);
      faces.push(a + n + j, a + n + i, b + n + j, a + n + i, b + n + i, b + n + j);
    }
    const top = n * 2 * (levels.length - 1);
    faces.push(top + i, top + j, top + n + i, top + j, top + n + j, top + n + i);
  }
  return { vertices, faces, segmentLabels: new Uint32Array(faces.length / 3) };
}

function photograph(kind: "band" | "gray" | "patch" | "red" = "band") {
  const width = 260, height = 240;
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const body = x >= 34 && x < 226 && y >= 38 && y < 198;
    const band = body && y < 62 && kind !== "gray" && (kind !== "patch" || x === 130);
    data.set(band ? (kind === "red" ? [185, 38, 40, 255] : [35, 123, 172, 255])
      : body ? [225, 222, 221, 255] : [78, 82, 82, 255], 4 * (y * width + x));
  }
  return { width, height, data };
}

it("maps a reference stripe to the complete outer ring, including the unseen back", async () => {
  const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
  const mesh = vessel();
  const result = await findReferenceRimBand(mesh, [photograph()], scad.renderToStl);
  expect(result?.depth).toBeCloseTo(3, 1);
  expect(result?.band.length).toBe(48 * 2 * 3);
  const selected = new Set(result?.band);
  expect([...selected].every(face => {
    const z = [0, 1, 2].map(i => mesh.vertices[mesh.faces[face * 3 + i] * 3 + 2]);
    return Math.min(...z) >= 17 && Math.min(...z) < 20;
  })).toBe(true);
  expect(result?.body.length).toBe(mesh.faces.length / 3 - selected.size);
}, 20000);

it("abstains for a square vessel, weak colour evidence, or conflicting views", async () => {
  const render = async () => { throw Error("No supported profile should be generated"); };
  expect(await findReferenceRimBand(vessel(true), [photograph()], render)).toBeNull();
  expect(await findReferenceRimBand(vessel(), [photograph("gray")], render)).toBeNull();
  expect(await findReferenceRimBand(vessel(), [photograph("patch")], render)).toBeNull();
  expect(await findReferenceRimBand(vessel(), [photograph(), photograph("red")], render)).toBeNull();
});

it.skipIf(!process.env.CYM_AUTO_RIM_CASES)("uses original benchmark photo pixels and native face IDs", async () => {
  const { model, photos, truth } = JSON.parse(readFileSync(process.env.CYM_AUTO_RIM_CASES!, "utf8"));
  const geometry = JSON.parse(readFileSync(model, "utf8"));
  const expected: number[] = JSON.parse(readFileSync(truth, "utf8"));
  const mesh: BandMesh = {
    vertices: geometry.vertices.flat(), faces: geometry.faces.flat(),
    segmentLabels: new Uint32Array(geometry.faces.length),
  };
  for (const { raw, width, height, name } of JSON.parse(readFileSync(photos, "utf8"))) {
    const data = new Uint8ClampedArray(readFileSync(raw));
    const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
    const result = await findReferenceRimBand(mesh, [{ width, height, data }], scad.renderToStl);
    expect(result, name).not.toBeNull();
    expect(result!.depth, name).toBeGreaterThan(4.5);
    expect(result!.band.length, name).toBe(expected.filter(label => label === 2).length);
    expect(result!.band.every(face => expected[face] === 2), name).toBe(true);
  }
}, 20000);
