import { expect, it, vi } from "vitest";
import { bindSemanticRegions, parseSemanticAnalysis } from "./semanticReference";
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
