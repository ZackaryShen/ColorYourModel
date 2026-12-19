// Run via vite-node, using the same OpenSCAD WASM and CYM mesh code as the application.
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createOpenSCAD } from "openscad-wasm";
import { seedVolumes, type SeedView } from "../src/components/Reference/whiteSeedVolume";
import { reviewedSeedCut } from "../src/components/Reference/whiteSeedReview";

const [mesh, label, output] = process.argv.slice(-3);
const read = (key: string) => Uint8Array.from(readFileSync(join(mesh, key))).buffer;
const v = new Float32Array(read("v"));
const f = new Uint32Array(read("f"));
const labels = new Uint32Array(read("labels"));
if (labels.length * 3 !== f.length || v.length % 3 || f.some(i => i >= v.length / 3))
  throw Error("Bad mesh");
const parent: number[] = [];
labels.forEach((id, face) => { if (id === Number(label)) parent.push(face); });
const views: SeedView[] = JSON.parse(readFileSync(join(output, "seeds.json"), "utf8"));
const cores = await seedVolumes(v, f, parent, views, async source => {
  const scad = await createOpenSCAD({print() {}, printErr() {}});
  return scad.renderToStl(source);
});
const selected = cores ? reviewedSeedCut(v, f, parent, cores, views) : [];
const stats = {
  parent: parent.length, count: selected.length, remainder: parent.length - selected.length,
  positive: cores?.positive.length ?? 0, negative: cores?.negative.length ?? 0,
};
writeFileSync(join(output, "faces.json"), JSON.stringify(selected));
writeFileSync(join(output, "partition.json"), JSON.stringify(stats));
