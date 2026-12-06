import { expect, test } from "vitest";
import { bindSemanticReliefRibGroup, proposeSemanticReliefRibGroups, type SemanticReliefRibGroup } from "./semanticReliefRibGroups";

const group = (side: "left" | "right"): SemanticReliefRibGroup => ({
  side, id: side === "left" ? 501 : 502, faceIndices: side === "left" ? [2, 4] : [8, 10],
  point: side === "left" ? [.25, .5] : [.75, .5], bbox: [.1, .1, .9, .9], polygon: [], angles: [],
  pixels: 72, lineCount: 5,
});

const back = {
  parity: "direct" as const,
  sourceTowardCamera: [0, 1] as const,
  targetTowardCamera: [.2, .92, .05] as const,
};

const groups = [group("left"), group("right")];

test("binds visible sides only for compatible, registered camera directions", () => {
  expect(bindSemanticReliefRibGroup(groups, { ...back, side: "right" })?.id).toBe(502);
  expect(bindSemanticReliefRibGroup(groups, { ...back, side: "left" })?.id).toBe(501);
  expect(bindSemanticReliefRibGroup(groups, { ...back, parity: "reflected", side: "right" })).toBeNull();
  expect(bindSemanticReliefRibGroup(groups, { ...back, parity: "unknown", side: "right" })).toBeNull();
  expect(bindSemanticReliefRibGroup(groups, { ...back, sourceTowardCamera: undefined, side: "right" })).toBeNull();
  expect(bindSemanticReliefRibGroup(groups, { ...back, targetTowardCamera: [0, -1, 0], side: "right" })).toBeNull();
  expect(bindSemanticReliefRibGroup(groups, { ...back, targetTowardCamera: [0, .001, 1], side: "right" })).toBeNull();
  expect(bindSemanticReliefRibGroup(groups.slice(0, 1), { ...back, side: "right" })).toBeNull();
});

function stripMesh(hideRight = false, protectOneFace = false, ribs = 6) {
  const size = 144, center = 72;
  // Triangle winding and normals encode a ridge with two opposite flanks.
  const vertices = [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 1, .8, 0, 1, -.8];
  const faces: number[] = [0, 1, 2];
  const raster = new Int32Array(size * size).fill(-1);
  const protectedIds = new Set<number>();
  const faceIds = { left: new Set<number>(), right: new Set<number>() };
  for (let y = 42; y < 115; y++) for (let x = 17; x < 127; x++) {
    const bank = x < center ? "left" : "right";
    if (hideRight && bank === "right") continue;
    let id = 0;
    const outward = Math.abs(x - center);
    const profile = Math.round(y + .38 * outward) - 56;
    const line = Math.floor(profile / 7), phase = profile % 7;
    if (outward >= 17 && outward <= 49 && line >= 0 && line < ribs && phase >= 0 && phase <= 3) {
      id = faces.length / 3;
      faces.push(0, 1, phase < 2 ? 3 : 4);
      faceIds[bank].add(id);
      if (protectOneFace && !protectedIds.size) protectedIds.add(id);
    }
    raster[y * size + x] = id;
  }
  return {
    mesh: { vertices, faces }, raster: { width: size, height: size, firstHit: raster, towardCamera: [0, 0, 1] as [number, number, number] },
    editable: Uint32Array.from(Array.from({ length: faces.length / 3 }, (_, id) => id).filter(id => !protectedIds.has(id))),
    faceIds, protectedIds,
    frame: { upper: [.5, .385] as [number, number], lower: [.5, .58] as [number, number] },
  };
}

test("groups repeat bands from visible editable triangle normals", async () => {
  const x = stripMesh(false, true);
  const found = await proposeSemanticReliefRibGroups(x.mesh, x.editable, x.raster, { frame: x.frame, modelUp: [0, 1, 0] });
  expect(found.map(x => x.side)).toEqual(["left", "right"]);
  for (const member of found) {
    expect(member.lineCount).toBeGreaterThanOrEqual(4);
    expect(member.faceIndices.every(id => x.faceIds[member.side].has(id) && !x.protectedIds.has(id))).toBe(true);
  }
});

test("does not fill an occluded bank or hallucinate a partner", async () => {
  const x = stripMesh(true);
  const found = await proposeSemanticReliefRibGroups(x.mesh, x.editable, x.raster, { frame: x.frame, modelUp: [0, 1, 0] });
  expect(found.map(x => x.side)).toEqual(["left"]);
  const flat = await proposeSemanticReliefRibGroups(x.mesh, x.editable.slice(0, 1), x.raster, { frame: x.frame, modelUp: [0, 1, 0] });
  expect(flat).toEqual([]);
});


test("rejects an isolated diagonal crease and respects cancellation", async () => {
  const x = stripMesh(false, false, 1);
  const options = { frame: x.frame, modelUp: [0, 1, 0] as const };
  expect(await proposeSemanticReliefRibGroups(x.mesh, x.editable, x.raster, options)).toEqual([]);
  await expect(proposeSemanticReliefRibGroups(x.mesh, x.editable, x.raster, { ...options, active: () => false }))
    .rejects.toMatchObject({ name: "AbortError" });
});
