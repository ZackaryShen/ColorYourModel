// @vitest-environment node
import { readFileSync } from "node:fs";
import { it, expect } from "vitest";
import { createOpenSCAD } from "openscad-wasm";
import { bottomMarkers, flatMarkers, unpackFigureReply, directFigureLabels, figureLabels, figureLayers, figureLayerNames, zoneNames, figurePoints, spacing } from "./figure";
import catalog from "./figureCatalog.json";
import { figureEnvelope } from "./figureEnvelope";

it("keeps dots inside the silhouette and off empty space", () => {
  const firstHit = new Int32Array(128 * 96).fill(-1);
  for (let y = 20; y < 93; y++) firstHit.fill(12, y * 128 + 12, y * 128 + 105);
  const dots = figurePoints({ firstHit, width: 128, height: 96 });
  expect(dots.length).toBeGreaterThan(2);
  for (const [i, p] of dots.entries()) {
    expect(p.face).toBe(12);
    expect(p.x).toBeGreaterThan(12);
    for (const q of dots.slice(i + 1))
      expect(Math.hypot(p.x - q.x, p.y - q.y)).toBeGreaterThanOrEqual(spacing);
  }
});
const answer = {
  layout: "fragments",
  evidence: ["pose", "wing"],
  layers: { wing: [1, 3, 0, 99], body: [3, 4, 5], unknown: [2] },
};
it("keeps terminal and conflicting points out of the refinement request", () => {
  const plan = figureLayers(answer, 5);
  expect(plan.refine.dots.map(d => d?.layer ?? null)).toEqual([null, null, null, "body", "body"]);
  expect(figureLabels(plan, { regions: { face: [1, 2, 3, 4], hand: [5] } })).toMatchObject({
    labels: ["wing", null, null, "face", "hand"], conflicts: 1,
  });
});
it("requires local evidence to revise a layer and refuses competing claims", () => {
  const plan = figureLayers(answer, 5);
  expect(figureLabels(plan, { regions: { jacket: [4], face: [5, 5], hand: [5] } })).toMatchObject({
    labels: ["wing", null, null, null, null], conflicts: 3,
  });
  expect(figureLabels(plan).labels).toEqual(["wing", null, null, null, null]);
});
it("requires distinct corroboration and never grants an unknown layer", () => {
  for (const reply of [
    { ...answer, evidence: ["pose", " pose "] },
    { ...answer, layout: "reject" },
    { ...answer, layers: { constructor: [1], unknown: [2] } },
    null,
  ]) expect(figureLayers(reply, 2).layers).toEqual([null, null]);
});
it("measures a shallower depth than lateral reach from OpenSCAD", async () => {
  const profile = await figureEnvelope(async (src) => {
    const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
    return scad.renderToStl(src);
  });
  expect(profile[0][0]).toBe(0);
  expect(profile[0][1]).toBeGreaterThan(0.9);
  expect(profile[profile.length - 1][0]).toBeLessThan(0.71);
});

it("keeps a simplified chibi face sparse and never splits paint-only markings", () => {
  const plan = figureLayers({
    ...answer, traits: ["chibi", "simplified", "exaggerated", "invented"],
    layers: { body: [1, 2, 3, 4] }, zones: { head: [1, 2, 3, 4] },
  }, 4);
  expect(plan.refine.traits).toEqual(["chibi", "exaggerated", "simplified"]);
  const out = figureLabels(plan, { regions: { fringe: [1], eye: [2], eyebrow: [3] }, paintOnly: [3, 3, 90] });
  expect(out.labels).toEqual(["fringe", "eye", null, null]);
  expect(out.review).toEqual(new Set([2]));
  expect(out.paintOnly).toBe(1);
});

it("allows skin, a sleeve and an armor plate on the same anatomical site", () => {
  const plan = figureLayers({
    ...answer, traits: ["partialArmor"], zones: { arm: [1, 2, 3, 4] },
    layers: { body: [1, 4], clothing: [2], gear: [3] },
  }, 4);
  const out = figureLabels(plan, { regions: { arm: [1], sleeve: [2, 4], bracer: [3] } });
  expect(out.labels).toEqual(["arm", "sleeve", "bracer", "sleeve"]);
  expect(out.review).toEqual(new Set([4]));
});

it("allows a fully armored figure without skin or symmetric limbs", () => {
  const plan = figureLayers({
    ...answer, traits: ["fullArmor"], layers: { gear: [1, 2, 3, 4] },
    zones: { head: [1], torso: [2], hand: [3], leg: [4] }, sealed: [1],
  }, 4);
  const out = figureLabels(plan, { regions: { helmet: [1], breastplate: [2], gauntlet: [3], greave: [4] } });
  expect(out.labels).toEqual(["helmet", "breastplate", "gauntlet", "greave"]);
  expect(out.review.size).toBe(0);
});

it("keeps a visor distinct from an exposed eye and rejects hidden anatomy", () => {
  const plan = figureLayers({
    ...answer, traits: ["fullArmor"], layers: { gear: [1, 2], body: [3, 4] },
    zones: { head: [1, 2, 3], foot: [4] }, sealed: [1, 2],
  }, 4);
  const out = figureLabels(plan, { regions: { visor: [1], eye: [2, 3], eyebrow: [4] } });
  expect(out.labels).toEqual(["visor", null, "eye", null]);
  expect(out.review).toEqual(new Set([3]));
  expect(out.conflicts).toBe(2);
});

it("does not trust an ambiguous site to override a surface", () => {
  const plan = figureLayers({
    ...answer, layers: { clothing: [1, 2] }, zones: { head: [1], leg: [1], mystery: [2] },
  }, 2);
  expect(figureLabels(plan, { regions: { helmet: [1], pants: [2] } }).labels).toEqual([null, "pants"]);
});

it("keeps the model's layer and site schema in sync with the local catalog", () => {
  const text = readFileSync("src-tauri/src/commands/figure_layer_prompt.txt", "utf8");
  const schema = JSON.parse(text.match(/\{.*\}/)![0]);
  expect(Object.keys(schema.layers).sort()).toEqual(Object.keys(figureLayerNames).sort());
  expect(Object.keys(schema.zones).sort()).toEqual(Object.keys(zoneNames).sort());
  for (const [key, part] of Object.entries(catalog)) {
    expect(Object.keys(figureLayerNames)).toContain(part.layer);
    expect(part.name).toHaveLength(2);
    if ("sealed" in part && part.sealed) expect(part.layer).toBe("gear");
    expect(part.color).toMatch(/^#[a-f0-9]{6}$/);
    expect(part.zones.length === 0).toBe(key in figureLayerNames);
    for (const site of part.zones) expect(["*", ...Object.keys(zoneNames)]).toContain(site);
  }
});

const portrait = { layout: "figure", evidence: ["split fringe", "collar emblem"] };

it("keeps raised hands and a pedestal on a bust without inventing legs or decorating a cut", () => {
  const plan = figureLayers({
    ...portrait, extent: "bust", traits: ["chibi", "partialArmor"],
    layers: { body: [1, 2], gear: [3, 4], base: [5, 6], clothing: [7] },
    zones: { head: [1], hand: [2], torso: [3], leg: [4] }, cutSurfaces: [6, 6, -1, 8],
  }, 7);
  expect(plan.refine.dots.map(d => d?.zone ?? null)).toEqual(["head", "hand", "torso", null, null, null, null]);
  expect(figureLabels(plan, { regions: {
    fringe: [1], hand: [2], breastplate: [3], greave: [4], shirt: [6], footwear: [7],
  } })).toMatchObject({
    extent: "bust", labels: ["fringe", "hand", "breastplate", null, "base", null, null], cuts: 1, conflicts: 2,
  });
});

it("allows belts on waist-up figures and leaves an arbitrary partial sculpture unrestricted", () => {
  const classify = (extent: string) => directFigureLabels({
    ...portrait, extent, regions: { neck: [1], belt: [2], leg: [3], base: [4], face: [5] }, cutSurfaces: [5],
  }, 5).labels;
  expect(classify("head")).toEqual(["neck", null, null, "base", null]);
  expect(classify("upperBody")).toEqual(["neck", "belt", null, "base", null]);
  for (const extent of ["partial", "whole", "unknown", "constructor"]) {
    expect(classify(extent)).toEqual(["neck", "belt", "leg", "base", null]);
  }
});

it("never applies a portrait constraint across loose parts or relaxes identity checks", () => {
  const part = { ...portrait, extent: "head", regions: { footwear: [1] } };
  expect(directFigureLabels({ ...part, layout: "fragments" }, 1).labels).toEqual(["footwear"]);
  expect(directFigureLabels({ ...part, evidence: ["face"], regions: { face: [1] } }, 1).labels).toEqual([null]);
});

it("checks echoed ID triples against the exact marked view and never treats their coordinates as IDs", () => {
  const points = [{ x: 2, y: 3, face: 5 }, { x: 4, y: 3, face: 6 }, { x: 5, y: 7, face: 8 }];
  const reply = unpackFigureReply({
    ...portrait, extent: "whole", layers: { body: [[1, 2, 3], [2, 5, 3], 3] },
    zones: { head: [[1, 2, 3]] }, cutSurfaces: [[3, 5, 7]],
  }, points, "bust");
  const plan = figureLayers(reply, 3);
  expect(plan.refine.extent).toBe("bust");
  expect(plan.refine.dots).toEqual([{ layer: "body", zone: "head", sealed: false }, null, null]);
  const detail = unpackFigureReply({ regions: { hair: [[1, 2, 3]] } }, points);
  expect(figureLabels(plan, detail).labels).toEqual(["hair", null, null]);
});

it("uses all three vertices on the model bottom and ignores a completely flat print", () => {
  const points = [{ x: 10, y: 11, face: 0 }, { x: 11, y: 12, face: 1 }];
  const mesh = { vertices: [0,0,0, 1,0,0, 0,0,1, 0,1,0], faces: [0,1,2, 0,1,3] };
  expect(bottomMarkers(mesh, points, [0,1,0], 1)).toEqual([1]);
  expect(bottomMarkers(mesh, points, [0,0,1], 1)).toEqual([2]);
  mesh.vertices[10] = 0;
  expect(bottomMarkers(mesh, points, [0,1,0], 1)).toEqual([]);
});

it("protects a confirmed bottom when extent is unknown and rejects cuts on curved surfaces", () => {
  const points = [{ x: 8, y: 8, face: 0 }, { x: 28, y: 8, face: 0 }];
  const mesh = { vertices: [0,0,0, 1,0,0, 0,0,1, 0,1,0], faces: [0,1,2, 0,1,3] };
  const raster = { firstHit: new Int32Array(40 * 20), width: 40, height: 20 };
  for (const x of [4,12]) raster.firstHit[8*40+x] = 1;
  const flat = flatMarkers(mesh, points, raster);
  expect(flat).toEqual([2]);
  const reply = unpackFigureReply({
    ...portrait, extent: "unknown", cutSurfaces: [1,2], regions: { sleeve: [1,2] },
  }, points, "auto", { flat, bottom: [2] });
  expect(directFigureLabels(reply, 2)).toMatchObject({ labels: ["sleeve", null], extent: "partial", cuts: 1 });
});
