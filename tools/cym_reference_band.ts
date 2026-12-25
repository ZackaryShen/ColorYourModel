// Use the same constrained OpenSCAD template and native face order as the UI.
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createOpenSCAD } from "openscad-wasm";
import { findReferenceRimBand } from "../src/components/Reference/referenceRim";

const dir = process.argv.at(-1)!;
const read = (file: string) => Uint8Array.from(readFileSync(join(dir, file))).buffer;
const mesh = {
  vertices: new Float32Array(read("v")),
  faces: new Uint32Array(read("f")),
  segmentLabels: new Uint32Array(read("labels")),
};
const sizes: [number, number][] = JSON.parse(readFileSync(join(dir, "sizes.json"), "utf8"));
const images = sizes.map(([width, height], i) => ({
  width, height, data: new Uint8ClampedArray(read(i + ".rgba")),
}));
const scad = await createOpenSCAD({ print() {}, printErr() {} });
const match = await findReferenceRimBand(mesh, images, scad.renderToStl);
writeFileSync(join(dir, "result.json"), JSON.stringify(match && {
  depth: match.depth, band: Array.from(match.band), body: Array.from(match.body),
}));
