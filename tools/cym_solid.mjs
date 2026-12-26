// Render only these templates with validated numeric parameters.
import { readFileSync } from "node:fs";
import { createOpenSCAD } from "openscad-wasm";

const templates = new Map([
  ["box", "cube([1, 1, 1]);"],
  ["cylinder", "cylinder(h=1, r=1, $fn=64);"],
]);

const kind = process.argv[2];
if (process.argv.length !== 3 || (kind !== "profile" && !templates.has(kind))) {
  throw new Error("Expected a box, cylinder or profile template");
}

let source = templates.get(kind);
if (kind === "profile") {
  const { profile, height } = JSON.parse(readFileSync(0, "utf8"));
  if (!Array.isArray(profile) || profile.length < 3 || profile.length > 32 ||
      !profile.every(point => Array.isArray(point) && point.length === 2 && point.every(Number.isFinite)) ||
      !Number.isFinite(height) || height <= 0) {
    throw new Error("Expected 3 to 32 finite 2D points and positive height");
  }
  source = `linear_extrude(height=${height}) polygon(points=${JSON.stringify(profile)});`;
}

const diagnostics = [];
const { FS, callMain } = (await createOpenSCAD({
  print() {},
  printErr(message) { diagnostics.push(message); },
})).getInstance();
FS.writeFile("/solid.scad", source);
if (callMain(["/solid.scad", "-o", "/solid.off"]) !== 0) {
  throw new Error(diagnostics.join("\n") || "OpenSCAD OFF export failed");
}
process.stdout.write(FS.readFile("/solid.off", { encoding: "utf8" }));
