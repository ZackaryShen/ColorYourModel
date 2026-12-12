import { expect, it } from "vitest";
import { bindPhotoMaterials, reviewObliqueDetails } from "./photoMaterials";
import { partitionSemanticCandidates, type SemanticCandidate } from "./semanticReference";

it("splits the matched material across whole parts while retaining an existing bounded feature", () => {
  const base: SemanticCandidate = {
    name: "shell",
    id: "a",
    kind: "part",
    accepted: true,
    faceIndices: [0, 1, 2, 3],
    geometryRelief: false,
    evidence: { image: 1, point: [0.2, 0.3] },
    partIds: [1],
    anchor: null,
    contour: [],
    color: null,
  };
  const parts = new Map([
    [1, [0, 1, 2, 3]],
    [2, [4, 5]],
  ]);
  const detail = { ...base, kind: "detail" as const, id: "badge", geometryRelief: true, faceIndices: [1] };
  const material = {
    faceIndices: [0, 1, 4],
    rgb: [148, 20, 26] as [number, number, number],
    point: [0.4, 0.5] as [number, number],
    light: false,
  };
  const bound = bindPhotoMaterials([base, detail], [material], 0, parts, true);
  const selected = partitionSemanticCandidates(bound);
  expect(selected.map((c) => c.faceIndices)).toEqual([[2, 3], [1], [0, 4]]);
  expect(selected[2].evidence.image).toBe(1);
  const restored = partitionSemanticCandidates(
    bound.map((c) => (c.id === selected[2].id ? { ...c, accepted: false } : c)),
  );
  expect(restored[0].faceIndices).toEqual([0, 2, 3]);
});

it("adds unseen matching surfaces only on request and returns them to the whole part on deselection", () => {
  const shell: SemanticCandidate = { id: "s", name: "shell", kind: "part", accepted: true,
    evidence: { image: 1, point: [0.3, 0.4] }, faceIndices: [0, 1, 2, 3, 4], partIds: [1],
    anchor: null, contour: [], color: null };
  const parts = new Map([[1, shell.faceIndices]]);
  const patch = { faceIndices: [0], oppositeFaces: [1, 2, 3, 4], rgb: [122, 3, 5] as [number, number, number],
    point: [0.2, 0.4] as [number, number], light: false };
  const trim = { ...shell, id: "badge", kind: "detail" as const, geometryRelief: true, faceIndices: [3] };
  const bound = bindPhotoMaterials([shell, trim], [patch, { ...patch, faceIndices: [4], oppositeFaces: [], light: true }], 0, parts, true);
  const faces = (items: SemanticCandidate[]) => partitionSemanticCandidates(items).map(c => c.faceIndices);
  expect(faces(bound)).toEqual([[1, 2], [3], [0], [4]]);
  const expanded = bound.map(c => c.id === bound[2].id ? { ...c, includeOpposite: true } : c);
  expect(faces(expanded)).toEqual([[], [3], [0, 1, 2], [4]]);
  expect(faces(expanded.map(c => ({ ...c, includeOpposite: false })))).toEqual(faces(bound));
});

it("keeps an unregistered oblique marking editable without automatically cutting its parent", () => {
  const shell: SemanticCandidate = { id: "shell", name: "body", kind: "part", accepted: true,
    evidence: { image: 1, point: [0.3, 0.4] }, faceIndices: [0, 1, 2], partIds: [1],
    anchor: null, contour: [], color: null };
  const mark: SemanticCandidate = { ...shell, id: "mark", kind: "detail", faceIndices: [1],
    evidence: { image: 2, point: [0.6, 0.4] }, contour: [[0, 0], [1, 0], [0, 1]], anchor: [0.3, 0.3] };
  const views = ["side", "oblique"] as const;
  const reviewed = reviewObliqueDetails([shell, mark], views);
  expect(reviewed[1]).toEqual({ ...mark, accepted: false });
  expect(partitionSemanticCandidates(reviewed)[0].faceIndices).toEqual([0, 1, 2]);
  expect(partitionSemanticCandidates(reviewed.map(c => ({ ...c, accepted: true })))[0].faceIndices).toEqual([0, 2]);
  expect(reviewObliqueDetails([shell, mark], ["oblique", "side"])[1].accepted).toBe(true);
  expect(reviewObliqueDetails([shell, { ...mark, geometryRelief: true }], views)[1].accepted).toBe(true);
  expect(reviewObliqueDetails([mark], views)[0].accepted).toBe(true);
});
