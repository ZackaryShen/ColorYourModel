// @vitest-environment node
import { expect, it } from "vitest";
import { createOpenSCAD } from "openscad-wasm";
import { bandFaces, bandTemplate, fitBand, type BandMesh } from "./band";

function cupWall() {
  const vertices: number[] = [],
    faces: number[] = [];
  const divisions = 24,
    layers = 10;
  for (const r of [10, 9]) {
    const start = vertices.length / 3;
    for (let h = 0; h <= layers; h++)
      for (let s = 0; s < divisions; s++) {
        const angle = (s * 2 * Math.PI) / divisions;
        vertices.push(r * Math.cos(angle), r * Math.sin(angle), -h);
      }
    for (let h = 0; h < layers; h++)
      for (let s = 0; s < divisions; s++) {
        const a = start + h * divisions + s,
          b = start + h * divisions + ((s + 1) % divisions),
          c = a + divisions,
          d = b + divisions;
        faces.push(...(r === 10 ? [a, c, b, b, c, d] : [a, b, c, b, d, c]));
      }
  }
  const mesh: BandMesh = {
    vertices,
    faces,
    segmentLabels: new Array(faces.length / 3).fill(0),
  };
  return { mesh, outerFaces: divisions * layers * 2 };
}

it("uses compiled OpenSCAD volume to select only the outer connected band, subtract the notch and vary width", async () => {
  const { mesh, outerFaces } = cupWall();
  const frame = fitBand([
    [10, 0, 0],
    [0, 10, 0],
    [-10, 0, 0],
    [10, 0, -2],
  ]);
  async function regions(width: number, angle: number) {
    const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
    return bandFaces(
      mesh,
      frame,
      await scad.renderToStl(bandTemplate(10, width, angle)),
      0,
      new Set(),
    );
  }
  const plain = await regions(5, 0),
    notched = await regions(5, 40),
    wider = await regions(8, 40);
  expect(plain).toHaveLength(240);
  expect(notched.length).toBeLessThan(plain.length);
  expect(notched.length).toBeGreaterThan(150);
  expect(notched.every((i) => i < outerFaces && i < 240)).toBe(true);
  expect(notched).not.toContain(0);
  expect(wider.length).toBeGreaterThan(notched.length);
  const squareVertices = Array.from(mesh.vertices);
  for (let i = 0; i < squareVertices.length; i += 3) {
    const x = squareVertices[i],
      y = squareVertices[i + 1];
    const scale =
      (Math.SQRT1_2 * Math.hypot(x, y)) / Math.max(Math.abs(x), Math.abs(y));
    squareVertices[i] *= scale;
    squareVertices[i + 1] *= scale;
  }
  const volume = await (
    await createOpenSCAD({ print: () => {}, printErr: () => {} })
  ).renderToStl(bandTemplate(10, 5, 0));
  expect(() =>
    bandFaces(
      { ...mesh, vertices: squareVertices },
      frame,
      volume,
      0,
      new Set(),
    ),
  ).toThrow(/circular/);
  expect(() => bandFaces(mesh, frame, volume, outerFaces, new Set())).toThrow(
    /outer wall/,
  );
}, 20000);
