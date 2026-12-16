import { expect, it } from "vitest";
import { geometryPreview } from "./geometryPreview";
import { partitionSemanticCandidates, type SemanticCandidate } from "./semanticReference";

const candidate = (id: string, faceIndices: number[], overrides: Partial<SemanticCandidate> = {}): SemanticCandidate => ({
  id,
  faceIndices,
  accepted: true,
  name: "AI-named outer housing",
  kind: "part",
  color: "#f28b00",
  evidence: { image: 1, point: [.5, .5] },
  partIds: [1],
  contour: [],
  anchor: null,
  ...overrides,
});
const ranges = [
  { firstFace: 0, endFace: 3 },
  { firstFace: 3, endFace: 6 },
  { firstFace: 6, endFace: 8 },
];
const labels = [30, 30, 5, 30, 30, 12, 30, 27];

it("splits a broad candidate at original object boundaries and at fusion labels", () => {
  const broad = candidate("whole", [0, 1, 2, 3, 4], { partIds: [5, 6] });
  expect(geometryPreview([broad], labels, ranges, true)).toEqual({
    groups: [
      { id: "geometry:0:3:30:candidate:whole", name: "部件 1 · 几何区 1", faceIndices: [0, 1], source: 0 },
      { id: "geometry:0:3:5:candidate:whole", name: "部件 1 · 几何区 2", faceIndices: [2], source: 0 },
      { id: "geometry:3:6:30:candidate:whole", name: "部件 2 · 几何区 1", faceIndices: [3, 4], source: 0 },
      { id: "geometry:3:6:12:pending", name: "部件 2 · 几何区 2", faceIndices: [5], source: null },
      { id: "geometry:6:8:30:pending", name: "部件 3 · 几何区 1", faceIndices: [6], source: null },
      { id: "geometry:6:8:27:pending", name: "部件 3 · 几何区 2", faceIndices: [7], source: null },
    ],
    split: 1,
    pending: 3,
  });
  const reversed = candidate("whole", [4, 3, 2, 1, 0], { partIds: [6, 5] });
  const zh = geometryPreview([broad], labels, ranges, true)!;
  const en = geometryPreview([candidate("unused", [], { accepted: false }), reversed], labels, ranges, false)!;
  expect(new Set(en.groups.map(group => group.id))).toEqual(new Set(zh.groups.map(group => group.id)));
  expect(en.groups.find(group => group.id === zh.groups[1].id)).toMatchObject({
    name: "Part 1 · Geometry region 2", source: 1,
  });
});

it("keeps confirmed outlines, relief and material regions after subtracting their faces", () => {
  const broad = candidate("remainder", [0, 1, 2, 3, 4, 5, 6, 7]);
  const outline = candidate("outline", [0, 2], {
    name: "Logo", contour: [[0, 0], [1, 0], [0, 1]], anchor: [.2, .2],
  });
  const relief = candidate("relief", [3, 5], { name: "Raised lettering", kind: "detail", geometryRelief: true });
  const material = candidate("material", [6, 7], {
    name: "Red stripe", kind: "material", geometryRelief: true, projection: "registered-detail",
  });
  const items = partitionSemanticCandidates([broad, outline, relief, material]);
  Object.freeze(items);
  for (const item of items) Object.freeze(item.faceIndices);
  const preview = geometryPreview(items, labels, ranges, false)!;
  expect(preview).toMatchObject({ pending: 0, split: 1 });
  expect(preview.groups.slice(2)).toEqual([outline, relief, material].map((item, index) => ({
    id: item.id, name: item.name, faceIndices: item.faceIndices, source: index + 1,
  })));
  expect(preview.groups.flatMap(group => group.faceIndices).sort((a, b) => a - b))
    .toEqual(broad.faceIndices);
  expect(items[0].faceIndices).toEqual([1, 4]);
  expect(preview.groups[2].faceIndices).not.toBe(outline.faceIndices);
});

it("preserves a single region's name and protects unchecked faces from pending suggestions", () => {
  const broad = candidate("whole", [0, 1]);
  const off = candidate("other", [1, 2, 7], { accepted: false });
  const material = candidate("material", [3, 5], { name: "Two-tone trim", kind: "material" });
  const relief = candidate("relief", [4, 6], { name: "Geometrically verified component", geometryRelief: true });
  const preview = geometryPreview([off, broad, material, relief], labels, ranges, false)!;
  expect(preview).toMatchObject({ split: 0, pending: 0 });
  expect(preview.groups).toEqual([
    { id: "whole", name: broad.name, source: 1, faceIndices: [0, 1] },
    { id: "material", name: material.name, source: 2, faceIndices: [3, 5] },
    { id: "relief", name: relief.name, source: 3, faceIndices: [4, 6] },
  ]);
});

it("allows geometry-only suggestions and retains zero as a valid fusion label", () => {
  expect(geometryPreview([candidate("unbound", [], { accepted: false })], [0, 0], [{ firstFace: 0, endFace: 2 }], false))
    .toEqual({
      groups: [{ id: "geometry:0:2:0:pending", name: "Part 1 · Geometry region 1", faceIndices: [0, 1], source: null }],
      pending: 1, split: 0,
    });
});

it("rejects incomplete, overlapping or invalid ranges and invalid labels", () => {
  expect(geometryPreview([], [], [], true)).toBeNull();
  expect(geometryPreview([], labels, [], true)).toBeNull();
  expect(geometryPreview([], labels.slice(1), ranges, true)).toBeNull();
  expect(geometryPreview([], [...labels, 1], ranges, true)).toBeNull();
  for (const middle of [
    { firstFace: 4, endFace: 6 }, { firstFace: 2, endFace: 6 },
    { firstFace: 3, endFace: 3 }, { firstFace: 3, endFace: 5.5 },
  ]) {
    expect(geometryPreview([], labels, [ranges[0], middle, ranges[2]], true)).toBeNull();
  }
  for (const label of [-1, 4.25, NaN, Infinity, 0x1_0000_0000]) {
    expect(geometryPreview([], [label, ...labels.slice(1)], ranges, true)).toBeNull();
  }
  const sparseLabels = [...labels];
  delete sparseLabels[1];
  expect(geometryPreview([], sparseLabels, ranges, true)).toBeNull();
});

it("rejects duplicate IDs and invalid face sets, including unchecked candidates", () => {
  for (const faces of [[2, 2], [-1], [8], [1.5], [NaN]]) {
    expect(geometryPreview([candidate("bad", faces, { accepted: false })], labels, ranges, true)).toBeNull();
  }
  expect(geometryPreview([candidate("first", [0, 1]), candidate("second", [1, 2])], labels, ranges, true)).toBeNull();
  expect(geometryPreview([candidate("same", [0]), candidate("same", [1])], labels, ranges, true)).toBeNull();
});

it("keeps paired body fits off reserved faces and separates only broad light finishes", () => {
  const body = { saddle:[[0],[3]], tank:[[1],[4]], panel:[[2],[5]] };
  const patch = candidate("finish", [1,2], { kind:"material", geometryRelief:true, lightPanel:true });
  const preview = (item: SemanticCandidate) => geometryPreview([item], labels, ranges, true, body)!.groups;
  expect(preview(patch).filter(g=>g.fitted)).toHaveLength(6);
  for (const protectedItem of [{...patch,accepted:false},{...patch,lightPanel:false}]) {
    const result = preview(protectedItem);
    expect(result.filter(g=>g.fitted).map(g=>g.faceIndices)).toEqual([[0],[3]]);
    expect(result.flatMap(g=>g.faceIndices).sort()).toEqual(protectedItem.accepted ? [0,1,2,3,4,5,6,7] : [0,3,4,5,6,7]);
  }
  expect(geometryPreview([],labels,ranges,true,{saddle:[[0],[1]]})!.groups.some(g=>g.fitted)).toBe(false);
});

it("keeps paired fork fits clear of protected material and manual exclusions", () => {
  const fit = { saddle:[[0],[3]], fork:[[1],[4]], boot:[[2],[5]] };
  const patch = candidate("finish", [1], { kind:"material", geometryRelief:true, lightPanel:true });
  const review = (items: SemanticCandidate[]) => geometryPreview(items, labels, ranges, false, fit)!.groups;
  expect(review([]).filter(g => g.fitted).map(g => g.name)).toContain("Fork lower · Part 2");
  const result = review([patch, candidate("excluded", [5], { accepted:false })]);
  expect(result.filter(g => g.fitted).map(g => g.faceIndices)).toEqual([[0],[3]]);
  expect(result.find(g => g.id === patch.id)?.faceIndices).toEqual([1]);
  expect(result.flatMap(g => g.faceIndices).sort()).toEqual([0,1,2,3,4,6,7]);
});
