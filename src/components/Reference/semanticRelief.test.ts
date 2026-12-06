import { afterEach, expect, it, vi } from "vitest";
import { isOppositeAssemblyView, rankReliefOptions, suggestSemanticReliefs } from "./semanticRelief";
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


const invoke = vi.hoisted(() => vi.fn());
const ribPhoto = vi.hoisted(() => vi.fn());
vi.mock("@tauri-apps/api/core", () => ({ invoke }));
vi.mock("./semanticReliefRibPhoto", () => ({ findSemanticReliefRibPhotoEvidence: ribPhoto }));
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function stubReliefRendering() {
  vi.stubGlobal("Image", class {
    width = 6;
    height = 4;
    async decode() {}
  });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
    drawImage() {}, fillRect() {}, fillText() {}, putImageData() {},
    createImageData(width: number, height: number) {
      return { data: new Uint8ClampedArray(width * height * 4) };
    },
  } as unknown as CanvasRenderingContext2D);
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/jpeg;base64,AA==");
}

async function recognizeWallMatches(innerFaces: number[]) {
  stubReliefRendering();
  const complete: SemanticReliefProposal = {
    id: 11, faceIndices: [30, 31, 32], bbox: [.18, .30, .68, .48], point: [.42, .40],
    polygon: [[.18, .30], [.68, .30], [.68, .48], [.18, .48]], angles: [24], pixels: 120,
    surface: { rimAlignment: .31, insetFraction: .29, insetCoverage: .94 },
  };
  const inner: SemanticReliefProposal = {
    ...complete, id: 12, faceIndices: innerFaces, bbox: [.34, .30, .63, .48], point: [.49, .39], pixels: 63,
    polygon: [[.34, .30], [.63, .30], [.63, .48], [.34, .48]],
  };
  const observations = ["weak context", "partial wall", "supported wall"].map(name => ({
    name, image: 1, point: [.52, .38] as Point, targetPoint: [.48, .39] as Point, profile: "recess-wall",
  }));
  invoke.mockImplementation(async (method: string, args) => {
    if (method === "observe_semantic_reliefs") return observations;
    const name = args.observation.name;
    return { id: name === "partial wall" ? 12 : 11,
      point: name === "weak context" ? [.30, .40] : name === "partial wall" ? [.55, .41] : [.525, .385] };
  });
  const url = "data:image/jpeg;base64,AA==";
  return suggestSemanticReliefs({ config: { endpoint: "", model: "", apiKey: "" },
    references: [{ dataUrl: url, view: "front" }], targetDataUrl: url, focus: "Find the inner wall", language: "en",
    partIds: new Map([[5, [30, 31, 32, 33]]]),
    reliefModel: async () => ({ proposals: [complete, inner],
      raster: { width: 6, height: 4, firstHit: new Int32Array(24).fill(30) } }),
  }, () => true);
}

it("selects one of two nested wall candidates and retains the corroborated source for a duplicate", async () => {
  const candidates = await recognizeWallMatches([31, 32]);
  expect(candidates.map(({ name, accepted }) => [name, accepted])).toEqual([
    ["supported wall", true], ["partial wall", false],
  ]);
  expect(candidates.find(candidate => candidate.accepted)?.evidence.point).toEqual([.525, .385]);
});

it("preserves a partial overlap for user review instead of treating it as the same wall", async () => {
  const candidates = await recognizeWallMatches([32, 33]);
  expect(candidates.map(({ name, accepted }) => [name, accepted])).toEqual([
    ["supported wall", true], ["partial wall", true],
  ]);
});


it("builds rib groups from two confirmed landmarks on the registered source and uses the requested side", async () => {
  stubReliefRendering();
  const slot: SemanticReliefProposal = {
    id: 21, faceIndices: [30], bbox: [.40, .29, .62, .31], point: [.52, .30],
    polygon: [[.40, .29], [.62, .29], [.62, .31], [.40, .31]], angles: [24], pixels: 120,
    surface: { rimAlignment: .99, insetFraction: .08, insetCoverage: .9 },
  };
  const panel: SemanticReliefProposal = {
    ...slot, id: 22, faceIndices: [31], point: [.52, .50], bbox: [.49, .45, .55, .55],
    polygon: [[.49, .45], [.55, .45], [.55, .55], [.49, .55]],
  };
  const ribGroup = { ...slot, id: 501, faceIndices: [33, 34], side: "left" as const, lineCount: 6 };
  const raster = new Int32Array(100).fill(-1);
  raster[34] = raster[35] = 30;
  raster[54] = raster[55] = 31;
  const seen: string[] = [];
  const verifiedRibPoint: Point = [.32, .51];
  ribPhoto.mockResolvedValue({ point: verifiedRibPoint, lineCount: 6 });
  invoke.mockImplementation(async (method: string, args) => {
    if (method === "observe_semantic_reliefs") return [
      { name: "Left bank of parallel ribs", profile: "strip", image: 1, point: [.30, .50] },
      { name: "Upper slot", profile: "slot", image: 1, point: [.52, .30] },
      { name: "Central shield", profile: "panel", image: 1, point: [.52, .50] },
    ];
    const name = args.observation.name;
    seen.push(name);
    if (name.startsWith("Left")) {
      expect(args.ids).toEqual([501]);
      expect(args.observation.profile).toBe("rib-group");
      expect(args.observation.point).toEqual(verifiedRibPoint);
    }
    return { id: name.startsWith("Left") ? 501 : name === "Upper slot" ? 21 : 22,
      point: name.startsWith("Left") ? [.46, .53] : args.observation.point };
  });
  const url = "data:image/jpeg;base64,AA==";
  const suggest = (source: Point) => suggestSemanticReliefs({ config: { endpoint: "", model: "", apiKey: "" },
    references: [{ dataUrl: url, view: "back" }], targetDataUrl: url, focus: "Inspect the rear features", language: "en",
    viewpoints: [{ image: 1, towardCamera: source }], partIds: new Map([[5, [30, 31, 33, 34]]]),
    reliefModel: async () => ({ proposals: [slot, panel],
      raster: { width: 10, height: 10, firstHit: raster, towardCamera: [0, 1, 0] },
      ribGroups: async (frame: { upper: Point; lower: Point }) => {
        expect(frame).toEqual({ upper: [.55, .35], lower: [.55, .55] });
        return [ribGroup];
      } }),
  }, () => true);
  const candidates = await suggest([0, 1]);
  expect(candidates.find(candidate => candidate.faceIndices.includes(33))?.evidence.point).toEqual(verifiedRibPoint);
  expect(ribPhoto).toHaveBeenCalledWith(url, {
    side: "left", parity: "direct", frame: { upper: [.52, .30], lower: [.52, .50] }, hint: [.30, .50],
  });
  expect(seen).toEqual(["Upper slot", "Central shield", "Left bank of parallel ribs"]);
  seen.length = 0;
  expect(await suggest([0, -1])).toEqual([]);
  expect(seen).toEqual([]);
  ribPhoto.mockResolvedValue(null);
  expect((await suggest([0, 1])).map(candidate => candidate.faceIndices)).toEqual([[30], [31]]);
  expect(seen).toEqual(["Upper slot", "Central shield"]);
});
