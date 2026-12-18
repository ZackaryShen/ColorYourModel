// A fixed template keeps all model-written text out of the interpreter.
import { readFileSync } from "node:fs";
import { createOpenSCAD } from "openscad-wasm";

const { shape, center, radii } = JSON.parse(readFileSync(0, "utf8"));
const primitives = new Map([
  ["oval", "cylinder(h=2,r=1,center=true,$fn=40);"],
  ["round", "sphere(r=1,$fn=24);"],
  ["box", "cube([2,2,2],center=true);"],
]);
const triple = a => Array.isArray(a) && a.length === 3 && a.every(Number.isFinite);
if (!primitives.has(shape) || !triple(center) || !triple(radii) || radii.some(x => x <= 0)) {
  throw new Error("Invalid reconstruction");
}
const source = `translate([${center}]) scale([${radii}]) ${primitives.get(shape)}`;
const scad = await createOpenSCAD({print() {}, printErr() {}});
process.stdout.write(await scad.renderToStl(source));
