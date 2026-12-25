import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createOpenSCAD } from "openscad-wasm";
import { geometryPreview } from "../src/components/Reference/geometryPreview";
import { motorcycleMaterials } from "../src/components/Reference/motorcycleMaterials";
import { motorcycleSurfaces } from "../src/components/Reference/motorcycleSurfaces";
import { bindWheelPrior, fitWheelPrior, inspectWheelPhotos, pairedWheels } from "../src/components/Reference/referenceTires";
import type { SemanticCandidate } from "../src/components/Reference/semanticReference";

interface Part {
  number: number;
  firstFace: number;
  endFace: number;
}

interface Job {
  images: { view: "side" | "oblique" | "back" | "unknown"; width: number; height: number }[];
  parts: Part[];
  wheelParts: number[];
}

const directory = process.argv.at(-1)!;
const read = (name: string) => Uint8Array.from(readFileSync(join(directory, name))).buffer;
const mesh = { vertices: new Float32Array(read("v")), faces: new Uint32Array(read("f")) };
const labels = Array.from(new Uint32Array(read("labels")));
const { images, parts, wheelParts }: Job = JSON.parse(readFileSync(join(directory, "job.json"), "utf8"));
const photos = images.map(({width, height}, slot) => ({
  width, height, data: new Uint8ClampedArray(read(`${slot}.rgba`)), colorSpace: "srgb" as const,
}));

async function render(source: string) {
  const scad = await createOpenSCAD({print() {}, printErr() {}});
  return scad.renderToStl(source);
}

async function preview() {
  const wheelPhotos = images.flatMap(({view}, slot) => view === "side" || view === "unknown"
    ? [{slot, pixels: photos[slot]}] : []);
  const photo = inspectWheelPhotos(wheelPhotos);
  const reject = (reason: string) => ({status: "withheld", reason});
  if (photo === "conflict") return reject("Conflicting wheel measurements in references");
  if (!photo && images.some(({view}) => view === "side")) return reject("No wheel measurement in the declared side views");
  if (!wheelPhotos.length && !images.some(({view}) => view === "oblique")) return reject("No side or oblique reference");

  const wheels = pairedWheels(mesh, parts, photo?.spacing ?? null);
  if (!wheels) return reject("Two aligned round wheel parts were not verified");
  const verified = wheels.map(wheel => parts.find(part => part.firstFace === wheel.firstFace)!.number);
  if (!verified.every(number => wheelParts.includes(number))) return reject("Wheel choices do not match CYM geometry");
  const prior = await fitWheelPrior(mesh, parts, photo, render);
  if (!prior) return reject("OpenSCAD wheel profile could not be verified");
  const body = motorcycleSurfaces(mesh, parts, wheels);
  if (!body) return reject("CYM chassis fit could not be verified");

  const items: SemanticCandidate[] = parts.filter(({number}) => wheelParts.includes(number)).map(part => ({
    id: String(part.number), name: "Wheel", kind: "part", color: null, accepted: true,
    contour: [], anchor: null, partIds: [part.number], evidence: {image: (photo?.slot ?? 0) + 1, point: [0, 0]},
    faceIndices: Array.from({length: part.endFace - part.firstFace}, (_, index) => part.firstFace + index),
  }));
  const candidates = bindWheelPrior(items, prior, false, photo);
  const grouped = candidates && geometryPreview(candidates, labels, parts, false, body);
  if (!grouped) return reject("CYM wheel and chassis regions could not be partitioned");
  const rearPhotos = images.flatMap(({view}, slot) => view === "back" ? [photos[slot]] : []);
  const primary = images.findIndex(({view}) => view !== "back");
  const materials = motorcycleMaterials(mesh, grouped.groups, candidates, photos[primary], false, parts, rearPhotos);
  if (!materials) return reject("Geometry and reference colors did not support the CYM material template");

  const output = new Uint32Array(labels.length);
  const regions = materials.map(({name, color, faceIndices}, index) => {
    const label = index + 1;
    for (const face of faceIndices) {
      if (!Number.isInteger(face) || face < 0 || face >= output.length || output[face]) {
        throw new Error("CYM returned overlapping or invalid native face IDs");
      }
      output[face] = label;
    }
    return {label, name, color, faces: faceIndices.length};
  });
  writeFileSync(join(directory, "result.u32"), Buffer.from(output.buffer));
  return {status: "preview", regions, wheelParts: verified,
    measuredSideView: photo ? photo.slot + 1 : null, rearViews: rearPhotos.length,
    geometryGroups: grouped.groups.length, photoSource: primary + 1,
    route: "CYM motorcycle material template with OpenSCAD wheel geometry"};
}

writeFileSync(join(directory, "result.json"), JSON.stringify(await preview()));
