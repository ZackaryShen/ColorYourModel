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
const croppedBracket = vi.hoisted(() => vi.fn());
const cavityPhoto = vi.hoisted(() => vi.fn());
vi.mock("@tauri-apps/api/core", () => ({ invoke }));
vi.mock("./semanticReliefRibPhoto", () => ({ findSemanticReliefRibPhotoEvidence: ribPhoto }));
vi.mock("./semanticReliefBracketCrop", () => ({
  cropBoundBracketSource: async (...args: unknown[]) => croppedBracket(...args) ?? null,
}));
vi.mock("./semanticReliefCavityPhoto", () => ({ findCavitySidePhotoEvidence: cavityPhoto }));
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  croppedBracket.mockReset();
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

it("keeps a verified rear wall when the separately verified side cannot reach the provider", async () => {
  stubReliefRendering();
  const rear: SemanticReliefProposal = {
    id: 11, faceIndices: [30], bbox: [.20, .3, .6, .6], point: [.45, .46],
    polygon: [[.20,.3],[.6,.3],[.6,.6],[.20,.6]], angles: [24], pixels: 600,
    surface: { rimAlignment: .31, insetFraction: .29, insetCoverage: .94 },
  };
  const firstHit = new Int32Array(10000).fill(-1);
  for (let row = 30; row < 60; row++) firstHit.fill(31, row * 100 + 61, row * 100 + 76);
  const unavailable = new Error("side verification unavailable");
  const rightRpc = vi.fn(() => { throw unavailable; });
  let showRear = true;
  invoke.mockImplementation(async (method: string, args) => {
    if (method === "observe_semantic_reliefs") {
      const observation = { profile: "recess-wall", image: 1, point: [.51,.38], targetPoint: [.49,.40] };
      const right = { ...observation, name: "Right inner wall" };
      return showRear ? [{ ...observation, name: "Rear inner wall" }, right] : [right];
    }
    return args.ids[0] === 702 ? rightRpc() : { id: 11, point: [.50,.38] };
  });
  cavityPhoto.mockResolvedValue({ point: [.63,.48] });
  const url = "data:image/jpeg;base64,AA==";
  const suggest = () => suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" }, references: [{ dataUrl: url, view: "front" }],
    targetDataUrl: url, focus: "Find the rear inner wall and the right inner wall", language: "en",
    partIds: new Map([[5, [29, 30, 31]]]), directImageSlots: [1],
    reliefModel: async () => ({
      proposals: [rear], raster: { width: 100, height: 100, firstHit },
      cavity: { mesh: { vertices: [], faces: [] }, find: async () => ({
        left: [29], right: [31], rear: [30],
        axes: { lateral: [1,0,0], inward: [0,1,0], up: [0,0,1] },
      }) },
    }),
  }, () => true);
  expect((await suggest()).map(({ name, faceIndices }) => ({ name, faceIndices }))).toEqual([
    { name: "Rear inner wall", faceIndices: [30] },
  ]);
  expect(rightRpc).toHaveBeenCalledOnce();
  showRear = false;
  await expect(suggest()).rejects.toBe(unavailable);
});

async function recognizeObservedWall(focus: string, name: string) {
  stubReliefRendering();
  const proposal: SemanticReliefProposal = {
    id: 11, faceIndices: [30, 31], bbox: [.18, .30, .68, .48], point: [.42, .40],
    polygon: [[.18, .30], [.68, .30], [.68, .48], [.18, .48]], angles: [24], pixels: 120,
    surface: { rimAlignment: .31, insetFraction: .29, insetCoverage: .94 },
  };
  invoke.mockImplementation(async (method: string) => method === "observe_semantic_reliefs"
    ? [{ name, focus, image: 1, point: [.52, .38], targetPoint: [.48, .39], profile: "recess-wall" }]
    : { id: proposal.id, point: [.54, .38] });
  const url = "data:image/jpeg;base64,AA==";
  return suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" }, references: [{ dataUrl: url, view: "front" }],
    targetDataUrl: url, focus, language: "zh", partIds: new Map([[5, proposal.faceIndices]]),
    reliefModel: async () => ({ proposals: [proposal], raster: {
      width: 6, height: 4, firstHit: new Int32Array(24).fill(30),
    } }),
  }, () => true);
}

it("keeps the requested wall when the model invents a direction for the candidate", async () => {
  const focus = "识别左侧盒盖中央凹下去的出纸槽内壁。孔洞中央的空气不属于模型表面。";
  const candidates = await recognizeObservedWall(focus, "左侧盒盖出纸槽右侧内壁");
  expect(candidates.map(({ name, faceIndices }) => ({ name, faceIndices }))).toEqual([
    { name: "左侧盒盖出纸槽内壁", faceIndices: [30, 31] },
  ]);
});

it("preserves a direction the user names after the wall", async () => {
  const candidates = await recognizeObservedWall("Find the inner wall on the right.", "Right inner wall");
  expect(candidates.map(candidate => candidate.name)).toEqual(["Right inner wall"]);
});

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

async function recognizeBracket(
  observed: Point, returned: Point, profile = "panel", separateVisiblePanel: boolean | "outside" | "other-photo" | "disjoint-alias" | "disjoint-independent" = false,
  focus = "Find the continuous molded front panel",
  bracketKind?: "upper" | "lower",
  selectedBracketOption = 8,
  retryReturned?: Point,
) {
  stubReliefRendering();
  const fallback: SemanticReliefProposal = {
    id: 7, faceIndices: [30], bbox: [.25, .3, .65, .5], point: [.43, .39],
    polygon: [[.25, .3], [.65, .3], [.65, .5], [.25, .5]], angles: [24], pixels: 30,
  };
  const disjoint = separateVisiblePanel === "disjoint-alias" || separateVisiblePanel === "disjoint-independent";
  const secondaryName = separateVisiblePanel === "disjoint-alias" ? "Right molded front panel" :
    separateVisiblePanel === "disjoint-independent" ? "Drain rim" : "Mounting surface";
  const seen: number[][] = [];
  invoke.mockImplementation(async (method: string, args) => {
    if (method === "observe_semantic_reliefs") return [
      { name: "Molded front panel", focus, image: 1, point: observed, targetPoint: [.43, .39], profile },
      ...(separateVisiblePanel ? [{ name: secondaryName, focus, image: separateVisiblePanel === "other-photo" || disjoint ? 2 : 1,
        point: [.65, .63], targetPoint: separateVisiblePanel === true ? [.63, .48] : [.63, .80],
        profile: "panel" }] : []),
    ];
    seen.push(args.ids);
    const point = args.reference.dataUrl.endsWith("AQ==") ? retryReturned : returned;
    return args.ids.includes(disjoint ? 10 : 8) ? point ? { id: disjoint ? 10 : selectedBracketOption, point } : null :
      { id: disjoint && args.observation.name === secondaryName ? 9 : 7, point: observed };
  });
  const url = "data:image/jpeg;base64,AA==";
  const firstHit = Int32Array.from({ length: 100 }, (_, i) => {
    const x = i % 10, y = Math.floor(i / 10);
    if (disjoint && y >= 7 && x >= 6) return 32;
    return y >= 3 && y < 6 && x >= 2 && x < 7 ? (x < 5 ? 30 : 31) : -1;
  });
  const candidates = await suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" },
    references: separateVisiblePanel === "other-photo" || disjoint
      ? [{ dataUrl: url, view: "front" }, { dataUrl: url, view: "oblique" }]
      : [{ dataUrl: url, view: "front" }],
    targetDataUrl: url, focus, language: "en",
    partIds: new Map([[5, [30, 31, 32]]]),
    bracketReliefs: [{ kind: bracketKind, faces: disjoint ? [30, 31] : [30, 31, 32], sources: [
      { image: 1, point: [.45, .44], size: [10, 10], bounds: [3, 4, 4, 1], compatibleMask: "Dw==" },
    ] }],
    reliefModel: async () => ({ proposals: disjoint ? [fallback, {
      ...fallback, id: 9, bbox: [.6, .7, 1, 1], point: [.8, .85], faceIndices: [32],
    }] : [fallback], raster: { width: 10, height: 10, firstHit } }),
  }, () => true);
  return { candidates, seen };
}

it("offers the complete visible surface among ordinary options and keeps its measured source point", async () => {
  const { candidates, seen } = await recognizeBracket([.35, .45], [.61, .45], "strip");
  expect(seen).toEqual([[8, 7]]);
  expect(candidates.map(candidate => [candidate.faceIndices, candidate.evidence.point])).toEqual([
    [[30, 31], [.45, .44]],
  ]);
});

it("uses the original path when an observation or the chosen source point disagrees with the bracket", async () => {
  const nearbyButWrong = await recognizeBracket([.35, .45], [.61, .75]);
  expect(nearbyButWrong.seen).toEqual([[8, 7], [7]]);
  expect(nearbyButWrong.candidates.map(candidate => candidate.faceIndices)).toEqual([[30]]);
  const outsideObservation = await recognizeBracket([.35, .75], [.61, .45]);
  expect(outsideObservation.seen).toEqual([[7]]);
  expect(outsideObservation.candidates.map(candidate => candidate.faceIndices)).toEqual([[30]]);
});

it("uses approximate hints only to name the connected surface and does not widen an explicit singular request", async () => {
  const broad = await recognizeBracket([.35, .45], [.61, .45], "strip", true);
  expect(broad.seen).toEqual([[8, 7]]);
  expect(broad.candidates[0]?.name).toContain("Mounting surface");
  const narrow = await recognizeBracket([.35, .45], [.61, .45], "panel", true, "Only identify the small center mounting pad");
  expect(narrow.seen).toEqual([[7], [7]]);
  expect(narrow.candidates.every(item => !item.faceIndices.includes(31))).toBe(true);
});

it("completes a broad lower surface from a substantial contained vote while leaving an upper vote unchanged", async () => {
  const lower = await recognizeBracket([.35, .45], [.61, .45], "panel", false,
    "Find the complete molded surface", "lower", 7);
  expect(lower.seen).toEqual([[8, 7]]);
  expect(lower.candidates.map(candidate => [candidate.faceIndices, candidate.evidence.point]))
    .toEqual([[[30, 31], [.45, .44]]]);
  const upper = await recognizeBracket([.35, .45], [.61, .45], "panel", false,
    "Find the complete molded surface", "upper", 7);
  expect(upper.seen).toEqual([[8, 7], [7]]);
  expect(upper.candidates[0]?.faceIndices).toEqual([30]);
});

it.each(["outside", "other-photo"] as const)(
  "leaves an ordinary duplicate unchecked when the complete locked surface contains it (%s)",
  async context => {
    const selections = await recognizeBracket([.35, .45], [.61, .45], "panel", context,
      "Find the complete molded surface");
    expect(selections.seen).toEqual([[8, 7], [7]]);
    expect(selections.candidates.map(item => [item.faceIndices, item.accepted]))
      .toEqual([[[30, 31], true], [[30], false]]);
  },
);

it("does not default to an unrestricted lower fragment after a whole-source proof fails verification", async () => {
  const result = await recognizeBracket([.35, .45], [.61, .75], "panel", false,
    "Find the complete lower molded surface", "lower");
  expect(result.seen).toEqual([[8, 7]]);
  expect(result.candidates).toEqual([]);
  const unproven = await recognizeBracket([.35, .75], [.61, .45], "panel", false,
    "Find the complete lower molded surface", "lower");
  expect(unproven.seen).toEqual([[7]]);
  expect(unproven.candidates[0]?.faceIndices).toEqual([30]);
});

it("maps a tight lower whole vote back to the original source and requires that original point", async () => {
  croppedBracket.mockResolvedValue({
    dataUrl: "data:image/jpeg;base64,AQ==",
    intoCrop: () => [.55, .57],
    intoOriginal: ([x]: Point) => x < .7 ? [.60, .45] : [.60, .75],
  });
  const grounded = await recognizeBracket([.35, .45], [.61, .75], "panel", false,
    "Find the complete lower molded surface", "lower", 8, [.60, .57]);
  expect(grounded.seen).toEqual([[8, 7], [8]]);
  expect(grounded.candidates.map(({ faceIndices, evidence }) => [faceIndices, evidence.point]))
    .toEqual([[[30, 31], [.45, .44]]]);
  const drifted = await recognizeBracket([.35, .45], [.61, .75], "panel", false,
    "Find the complete lower molded surface", "lower", 8, [.81, .57]);
  expect(drifted.seen).toEqual([[8, 7], [8]]);
  expect(drifted.candidates).toEqual([]);
});

it("unchecks a direction alias of the proven whole surface even if its fallback lands elsewhere", async () => {
  const alias = await recognizeBracket([.35, .45], [.61, .45], "panel", "disjoint-alias",
    "Find the complete molded front panel");
  expect(alias.candidates.map(({ name, faceIndices, accepted }) => [name, faceIndices, accepted])).toEqual([
    ["Requested complete connected molded surface", [30, 31], true], ["Right molded front panel", [32], false],
  ]);
  const independent = await recognizeBracket([.35, .45], [.61, .45], "panel", "disjoint-independent",
    "Find the complete molded front panel and the drain rim");
  expect(independent.candidates.map(({ name, accepted }) => [name, accepted])).toEqual([
    ["Requested complete connected molded surface", true], ["Drain rim", true],
  ]);
});
