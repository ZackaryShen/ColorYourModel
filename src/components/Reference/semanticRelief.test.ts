import { expect, it } from "vitest";
import { isOppositeAssemblyView, rankReliefOptions } from "./semanticRelief";
import type { Point } from "./referenceGeometry";
import type { SemanticReliefProposal } from "./semanticReliefGeometry";

it("ranks a complete triangular relief above a closer elongated groove", () => {
  const triangle: SemanticReliefProposal = {
    id: 1, faceIndices: [30,31], bbox: [.38,.4,.51,.5], point: [.45,.43],
    polygon: [[.38,.4],[.51,.4],[.445,.5]], angles: [15,24,36], pixels: 82,
  };
  const groove: SemanticReliefProposal = {
    id: 2, faceIndices: [50], bbox: [.39,.54,.61,.56], point: [.5,.55],
    polygon: [[.39,.54],[.61,.54],[.61,.56],[.39,.56]], angles: [15,24,36], pixels: 100,
    surface: { rimAlignment: .99, insetFraction: .05, insetCoverage: .92 },
  };
  expect(rankReliefOptions([groove, triangle], "triangle", [.50,.55])[0].id).toBe(1);
  expect(rankReliefOptions([triangle, groove], "slot", [.50,.55])[0].id).toBe(2);
});

it("keeps an inset wall and excludes its adjacent floor and outer riser", () => {
  const base: SemanticReliefProposal = {
    id: 1, faceIndices: [30], bbox: [.38,.4,.51,.5], point: [.45,.43],
    polygon: [[.38,.4],[.51,.4],[.51,.5],[.38,.5]], angles: [15,24,36], pixels: 100,
    surface: { rimAlignment: .27, insetFraction: .35, insetCoverage: .95 },
  };
  const floor = { ...base, id: 2, faceIndices: [29], point: [.45,.51] as [number, number],
    surface: { rimAlignment: .93, insetFraction: .21, insetCoverage: 1 } };
  const exterior = { ...base, id: 3, faceIndices: [28], point: [.45,.53] as [number, number],
    surface: { rimAlignment: .12, insetFraction: -.17, insetCoverage: .05 } };
  expect(rankReliefOptions([floor, exterior, base], "recess-wall", [.45,.51]).map(x => x.id)).toEqual([1]);
  expect(rankReliefOptions([floor], "recess", [.45,.51]).map(x => x.id)).toEqual([2]);
});

it("keeps the supported inner wall as a whole when a nearby trim fragment also passes the rim test", () => {
  const wall: SemanticReliefProposal = {
    id: 1, faceIndices: [30, 31], bbox: [.37,.35,.61,.45], point: [.42,.39],
    polygon: [[.37,.35],[.61,.35],[.61,.45],[.37,.45]], angles: [24,36,50], pixels: 2100,
    surface: { rimAlignment: .28, insetFraction: .28, insetCoverage: .94 },
  };
  const trim: SemanticReliefProposal = {
    ...wall, id: 2, faceIndices: [21], bbox: [.53,.46,.55,.50], point: [.54,.48], pixels: 61,
    polygon: [[.53,.46],[.55,.46],[.55,.50],[.53,.50]],
  };
  expect(rankReliefOptions([trim, wall], "recess-wall", [.50,.47]).map(x => x.id)).toEqual([1]);
  expect(rankReliefOptions([trim], "recess-wall", [.54,.48]).map(x => x.id)).toEqual([2]);
});

it("prefers the long inset bottom of a slot over a closer piece of the rim", () => {
  const floor: SemanticReliefProposal = {
    id: 1, faceIndices: [30], bbox: [.37,.44,.59,.46], point: [.48,.45],
    polygon: [[.37,.44],[.59,.44],[.59,.46],[.37,.46]], angles: [24,36], pixels: 300,
    surface: { rimAlignment: .99, insetFraction: .046, insetCoverage: .93 },
  };
  const rim: SemanticReliefProposal = {
    ...floor, id: 2, faceIndices: [40], bbox: [.44,.49,.61,.51], point: [.5,.5],
    polygon: [[.44,.49],[.61,.49],[.61,.51],[.44,.51]], pixels: 402,
    surface: { rimAlignment: .85, insetFraction: -.01, insetCoverage: .05 },
  };
  expect(rankReliefOptions([rim, floor], "slot", [.50,.50]).map(x => x.id)).toEqual([1]);
  const tilted: SemanticReliefProposal = {
    ...floor, bbox: [.42,.40,.58,.56], point: [.50,.48],
    polygon: [[.42,.414],[.434,.40],[.58,.546],[.566,.56]],
  };
  expect(rankReliefOptions([rim, tilted], "slot", [.50,.50]).map(x => x.id)).toEqual([1]);
  const fragment = { ...floor, id: 3, faceIndices: [41], pixels: 27, point: [.5,.5] as Point };
  expect(rankReliefOptions([rim, fragment, floor], "slot", [.50,.50]).map(x => x.id)).toEqual([1]);
  expect(rankReliefOptions([fragment], "slot", null).map(x => x.id)).toEqual([3]);
});

it("removes a small subset of the same wall when the model gives no location", () => {
  const face = {
    id: 1, faceIndices: [30, 31, 32], bbox: [.37,.35,.61,.45] as [number, number, number, number],
    point: [.42,.39] as [number, number],
    polygon: [[.37,.35],[.61,.35],[.61,.45],[.37,.45]] as [number, number][],
    angles: [24,36,50], pixels: 2100,
    surface: { rimAlignment: .28, insetFraction: .28, insetCoverage: .94 },
  };
  const bevel = { ...face, id: 2, faceIndices: [31], pixels: 60, angles: [8,15,24,36,50] };
  const otherWall = { ...bevel, id: 3, faceIndices: [54] };
  expect(rankReliefOptions([bevel, otherWall, face], "recess-wall", null)
    .map(({ id }) => id).sort()).toEqual([1, 3]);
});

it("offers no slot when the model only shows a raised strip", () => {
  const raised: SemanticReliefProposal = {
    id: 10, faceIndices: [18, 19], bbox: [.30,.45,.68,.48], point: [.48,.47],
    polygon: [[.30,.45],[.68,.45],[.68,.48],[.30,.48]], angles: [15,24], pixels: 330,
    surface: { rimAlignment: .99, insetFraction: -.13, insetCoverage: 0 },
  };
  expect(rankReliefOptions([raised], "slot", [.48,.47])).toEqual([]);
  expect(rankReliefOptions([raised], "strip", [.48,.47])).toEqual([raised]);
});

it("rejects an authenticated opposite assembly view without excluding a side or overhead lock", () => {
  expect(isOppositeAssemblyView([0, 1, .2], [0, -1])).toBe(true);
  expect(isOppositeAssemblyView([1, 0, .2], [0, -1])).toBe(false);
  expect(isOppositeAssemblyView([0, .1, 1], [0, -1])).toBe(false);
});
