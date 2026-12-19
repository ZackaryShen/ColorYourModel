// Run via vite-node, using the same OpenSCAD WASM and CYM mesh code as the application.
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createOpenSCAD } from "openscad-wasm";
import { seedVolumes, type SeedView } from "../src/components/Reference/whiteSeedVolume";
import { reviewedSeedCut, unsupportedIslands } from "../src/components/Reference/whiteSeedReview";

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
// A section fit may constrain the cut, but it must never cast a camera vote.
const path = join(output, "constraints.json");
const limits: Pick<SeedView, "positive" | "negative"> | undefined =
  existsSync(path) ? JSON.parse(readFileSync(path, "utf8")) : undefined;
const terminals = cores && limits ? {
  positive: cores.positive.concat(limits.positive),
  negative: cores.negative.concat(limits.negative),
} : cores;
let selected = terminals ? reviewedSeedCut(v, f, parent, terminals, views) : [];
if (selected.length && limits &&
    unsupportedIslands(v.length / 3, f, parent, selected, views, limits)?.size !== 0)
  selected = [];
const stats = {
  parent: parent.length, count: selected.length, remainder: parent.length - selected.length,
  positive: cores?.positive.length ?? 0, negative: cores?.negative.length ?? 0,
};
writeFileSync(join(output, "faces.json"), JSON.stringify(selected));
writeFileSync(join(output, "partition.json"), JSON.stringify(stats));
