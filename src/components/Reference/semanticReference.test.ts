import { expect, it, vi } from "vitest";
import { bindSemanticRegions, parseSemanticAnalysis, partitionSemanticCandidates, mergeRegisteredAssembly } from "./semanticReference";
import type { Point } from "./referenceGeometry";

const contour: Point[] = [[.2,.2],[.7,.2],[.7,.7],[.2,.7]];
const proposal = (name: string, partIds: number[], shape: Point[] = []) => ({
  name,
  kind: shape.length ? "detail" : "part",
  color: "#FE8800",
  evidence: { image: 1, point: [.3,.4] },
  partIds,
  contour: shape,
  anchor: shape.length ? [.4,.4] : null,
});
const result = (...regions: unknown[]) => ({
  subject: "Exaid tissue box", category: "object", message: "", regions,
});

it("keeps recognized parts besides a fabricated ID, bad evidence and invalid contours", () => {
  const parsed = parseSemanticAnalysis({ ...result(
    proposal("Yellow lid",[2]),
    proposal("Black faceplate",[1]),
    proposal("Fabricated part",[3,99]),
    { ...proposal("Unknown reference",[3]), evidence: { image: 3, point: [.2,.3] } },
    { ...proposal("Outside anchor",[3],contour), anchor: [.9,.9] },
    proposal("Crossing contour", [1], [[.1,.1],[.8,.8],[.1,.8],[.8,.1]]),
  ), rejected: 1 }, new Set([1,2,3]), 2);
  expect(parsed.subject).toBe("Exaid tissue box");
  expect(parsed.regions.map(p=>p.name)).toEqual(["Yellow lid","Black faceplate"]);
  expect(parsed.rejected).toBe(5);
});

it("binds a full part separately from a projected detail on the same source model", async () => {
  const map = new Map([[1,[8,9,10]], [2,[20,21]], [3,[33,34]]]);
  const selectContour = vi.fn(async () => [8]);
  const parsed = parseSemanticAnalysis(result(
    proposal("Yellow lid",[2,3]),
    proposal("Faceplate stripe",[1],contour),
  ), new Set(map.keys()), 1);
  const binds = await bindSemanticRegions(parsed.regions, {parts:map,selectContour});
  expect(binds.map(p=>p.faceIndices)).toEqual([[20,21,33,34],[8]]);
  expect(selectContour).toHaveBeenCalledWith(contour,[.4,.4],[1],expect.any(Function));
});

it("keeps unmatched outlines unchecked and abandons a stale mapping", async () => {
  const parts = new Map([[1,[8,9]]]);
  const parsed = parseSemanticAnalysis(result(proposal("Unmatched", [1],contour)), new Set(parts.keys()), 1);
  const map = { parts, selectContour: async () => [] };
  expect((await bindSemanticRegions(parsed.regions,map))[0].accepted).toBe(false);
  let active = true;
  const cancelled = await bindSemanticRegions(parsed.regions, {
    parts,
    selectContour: async () => { active=false; return [8]; },
  }, () => active);
  expect(cancelled).toEqual([]);
});

it("binds a visible local patch without exposing the occluded whole component", async () => {
  const parts = new Map([[1,[8,9]], [2,[11]]]);
  const parsed = parseSemanticAnalysis(result(
    proposal("Occluded cap", [1]),
    proposal("Mixed whole parts", [1,2]),
    proposal("Exposed badge", [2]),
    proposal("Exposed edge", [1], contour),
  ), new Set(parts.keys()), 1);
  const target = { parts, wholePartIds: new Set([2]), selectContour: async () => [8] };
  expect((await bindSemanticRegions(parsed.regions, target)).map(item => item.faceIndices))
    .toEqual([[], [], [11], [8]]);
});

it("gives selected local details their own faces while keeping the rest of their part", async () => {
  const parts = new Map([[1, [8, 9, 10]], [2, [20, 21]]]);
  const parsed = parseSemanticAnalysis(result(
    proposal("Black faceplate", [1]),
    proposal("Orange ring", [1], contour),
    proposal("White eye", [], contour),
    proposal("Yellow lid", [2]),
  ), new Set(parts.keys()), 1);
  const items = await bindSemanticRegions(parsed.regions, {
    parts,
    selectContour: vi.fn().mockResolvedValueOnce([8]).mockResolvedValueOnce([9]),
  });
  expect(partitionSemanticCandidates(items).map(item => item.faceIndices))
    .toEqual([[10], [8], [9], [20, 21]]);
  expect(partitionSemanticCandidates(items.map(item =>
    item.name === "Orange ring" ? { ...item, accepted: false } : item,
  )).map(item => item.faceIndices)).toEqual([[8, 10], [8], [9], [20, 21]]);
  expect(items[0].faceIndices).toEqual([8, 9, 10]);
});

it("keeps conflicts between details and contours that cross their parent visible", async () => {
  const parts = new Map([[1, [8, 9, 10]], [2, [20, 21]]]);
  const parsed = parseSemanticAnalysis(result(
    proposal("Black faceplate", [1]),
    proposal("Orange ring", [1], contour),
    proposal("White eye", [1], contour),
    proposal("Ambiguous border", [], contour),
  ), new Set(parts.keys()), 1);
  const items = await bindSemanticRegions(parsed.regions, {
    parts,
    selectContour: vi.fn().mockResolvedValueOnce([8]).mockResolvedValueOnce([8, 9])
      .mockResolvedValueOnce([10, 20]),
  });
  expect(partitionSemanticCandidates(items).map(item => item.faceIndices))
    .toEqual([[10], [8], [8, 9], [10, 20]]);
});

it("accepts a result containing all the parts and details of a multi-part model", () => {
  const parts = new Set([1]);
  const regions = Array.from({ length: 15 }, (_, i) => proposal("Region " + i, [1]));
  expect(parseSemanticAnalysis(result(...regions), parts, 1).regions).toHaveLength(15);
});

it("never binds an unfinished photo detail to its whole component", async () => {
  const parts = new Map([[1, [8, 9]]]);
  const detail = {
    ...proposal("Orange ring", [1]),
    kind: "detail",
    projection: "registered-detail",
  };
  const parsed = parseSemanticAnalysis(result(detail), new Set(parts.keys()), 1);
  expect(parsed.regions[0].projection).toEqual("registered-detail");
  expect(await bindSemanticRegions(parsed.regions, { parts, selectContour: vi.fn() }))
    .toMatchObject([{ accepted: false, faceIndices: [] }]);
  expect(parseSemanticAnalysis(result({ ...detail, projection: null }), new Set(parts.keys()), 1)
    .regions).toEqual([]);
});

it("uses an assembly witness only when it names an entire visible part in the locked view", () => {
  const existing = parseSemanticAnalysis(result(proposal("Rear cover", [8])), new Set([8, 9, 10]), 2).regions;
  const witness = { start: 4, end: 6, image: 2, point: [.74,.62] as Point, color: "#CC9205", confidence: .43 };
  const locked = { parts: new Map([[8,[4,5]], [9,[6,7,8]], [10,[9,10]]]), wholePartIds: new Set([8,9]) };
  const matches = [witness, { ...witness, start: 6, end: 8 }, { ...witness, start: 9, end: 11 }];
  expect(mergeRegisteredAssembly(existing, matches, locked, id => "Assembly part " + id, 2)).toEqual([
    { ...existing[0], evidence: { image: 2, point: [.74,.62] }, color: "#CC9205" },
  ]);
  expect(mergeRegisteredAssembly([], [witness], locked, id => "Assembly part " + id, 2)[0]?.partIds).toEqual([8]);
  const colored = { ...existing[0], kind: "material" as const };
  expect(mergeRegisteredAssembly([colored], [witness], locked, id => "Assembly part " + id, 2))
    .toEqual([{ ...colored, evidence: { image: 2, point: [.74,.62] }, color: "#CC9205" }]);
});

it("uses the name evidenced by the compact component and drops a competing adjacent label", () => {
  const side = parseSemanticAnalysis(result(
    { ...proposal("White trim", [8]), evidence: { image: 1, point: [.44, .46] }, color: "#F2F2F0" },
    { ...proposal("Green forehead badge", [8], contour), evidence: { image: 1, point: [.49, .44] } },
    { ...proposal("Orange panel", [9]), evidence: { image: 1, point: [.31, .47] } },
  ), new Set([8, 9]), 1).regions;
  const witness = { start: 4, end: 6, image: 1, point: [.497, .49] as Point, color: "#078634", confidence: .4,
    compactBounds: [.481, .463, .515, .518] as [number, number, number, number] };
  const locked = { parts: new Map([[8, [4, 5]], [9, [6, 7, 8]]]), wholePartIds: new Set([8, 9]) };
  const output = mergeRegisteredAssembly(side, [witness], locked, id => "Assembly part " + id, 1);
  expect(output).toContainEqual({
    name: "Green forehead badge", kind: "part", partIds: [8], color: "#078634",
    evidence: { image: 1, point: [.497, .49] }, contour: [], anchor: null,
  });
  expect(output.map(region => region.name)).toEqual(["Orange panel", "Green forehead badge"]);
  const fallback = mergeRegisteredAssembly([side[0]], [witness], locked, id => "Assembly part " + id, 1);
  expect(fallback.map(region => region.name)).toEqual(["Assembly part 8"]);
});

it("does not lend a neighboring neutral name to a resolved chromatic component", () => {
  const [white] = parseSemanticAnalysis(result({ ...proposal("White faceplate", [8]), color: "#FFFFFF",
    evidence: { image: 1, point: [.51, .54] } }), new Set([8]), 1).regions;
  const witness = { start: 4, end: 6, image: 1, point: [.497, .49] as Point, color: "#078634", confidence: .4,
    compactBounds: [.481, .463, .515, .518] as [number, number, number, number] };
  const locked = { parts: new Map([[8, [4, 5]]]), wholePartIds: new Set([8]) };
  expect(mergeRegisteredAssembly([white], [witness], locked, id => "Assembly part " + id, 1)[0].name)
    .toBe("Assembly part 8");
});
