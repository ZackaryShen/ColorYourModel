import { afterEach, expect, it, vi } from "vitest";
import { isOppositeAssemblyView, prepareManualCavityLeftWall, rankReliefOptions, suggestSemanticReliefs, type ReliefModel } from "./semanticRelief";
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

function manualCavityFixture() {
  const width = 64, height = 64;
  const firstHit = new Int32Array(width * height).fill(-1);
  for (let y = 20; y < 42; y++) {
    firstHit.fill(29, y * width + 12, y * width + 20);
    firstHit.fill(33, y * width + 20, y * width + 30);
    firstHit.fill(31, y * width + 34, y * width + 50);
  }
  for (let y = 50; y < 62; y++) firstHit.fill(29, y * width + 12, y * width + 23);
  const seed: SemanticReliefProposal = {
    id: 1, faceIndices: [30], bbox: [.23, .30, .61, .45], point: [.42, .39],
    polygon: [], angles: [], pixels: 180,
    surface: { rimAlignment: .3, insetFraction: .25, insetCoverage: .94 },
  };
  const walls = {
    left: [29, 33, 35], rear: [30], right: [31],
    axes: { lateral: [1, 0, 0], inward: [0, 1, 0], up: [0, 0, 1] } as const,
  };
  const parts = new Map([[5, [29, 30, 31, 33, 35, 36]]]);
  const model: ReliefModel = {
    raster: { width, height, firstHit }, proposals: [seed],
    cavity: { mesh: { vertices: [], faces: [] }, find: async () => walls },
  };
  return { model, parts, seed, walls, point: (x: number, y: number): Point => [(x + .5) / width, (y + .5) / height] };
}

it("requires the click and four-pixel raster patch to belong to the visible left wall", async () => {
  const { model, parts, point } = manualCavityFixture();
  let current = true;
  const result = await prepareManualCavityLeftWall(model, parts, () => current);
  expect(result?.proposal.faceIndices).toEqual([29, 33]);
  if (!result) throw Error("Expected a visible left-wall preview");
  expect(result.acceptsPick(point(20, 31), 29)).toBe(true);
  expect(result.acceptsPick(result.proposal.point, 33)).toBe(true);
  expect(result.acceptsPick(point(14, 31), 29)).toBe(false);
  expect(result.acceptsPick(point(17, 55), 29)).toBe(false);
  expect(result.acceptsPick(point(40, 31), 31)).toBe(false);
  expect(result.acceptsPick(point(20, 31), 35)).toBe(false);
  expect(result.acceptsPick(point(20, 31), null)).toBe(false);
  expect(result.acceptsPick([1, .5], 29)).toBe(false);
  current = false;
  expect(result.acceptsPick(point(20, 31), 29)).toBe(false);
});

it("abstains when the cavity is ambiguous or hidden in the locked view", async () => {
  const { model, parts, seed, walls } = manualCavityFixture();
  const ambiguous: ReliefModel = {
    ...model, proposals: [seed, { ...seed, id: 2, faceIndices: [36] }],
    cavity: { mesh: { vertices: [], faces: [] }, find: async (_, rear) => rear[0] === 30 ? walls : { ...walls, left: [31] } },
  };
  expect(await prepareManualCavityLeftWall(ambiguous, parts, () => true)).toBeNull();
  expect(await prepareManualCavityLeftWall(model, new Map([...parts, [6, [30]]]), () => true)).toBeNull();
  model.raster.firstHit.fill(-1);
  expect(await prepareManualCavityLeftWall(model, parts, () => true)).toBeNull();
});


const invoke = vi.hoisted(() => vi.fn());
const ribPhoto = vi.hoisted(() => vi.fn());
const rearSlotPhoto = vi.hoisted(() => vi.fn());
const trianglePhoto = vi.hoisted(() => vi.fn());
const croppedBracket = vi.hoisted(() => vi.fn());
const markedChin = vi.hoisted(() => vi.fn());
const cavityPhoto = vi.hoisted(() => vi.fn());
const rearPhoto = vi.hoisted(() => vi.fn());
vi.mock("@tauri-apps/api/core", () => ({ invoke }));
vi.mock("./semanticReliefRibPhoto", () => ({ findSemanticReliefRibPhotoEvidence: ribPhoto }));
vi.mock("./semanticReliefRearSlotPhoto", () => ({ findRearSlotPhotoEvidence: rearSlotPhoto }));
vi.mock("./semanticReliefTrianglePhoto", () => ({ findInvertedTrianglePhotoEvidence: trianglePhoto }));
vi.mock("./semanticReliefBracketCrop", () => ({
  cropBoundBracketSource: async (...args: unknown[]) => croppedBracket(...args) ?? null,
  markChinAnchor: async (...args: unknown[]) => markedChin(...args) ?? null,
}));
vi.mock("./semanticReliefCavityPhoto", () => ({
  findCavitySidePhotoEvidence: cavityPhoto,
  findCavityRearPhotoEvidence: rearPhoto,
}));
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  croppedBracket.mockReset();
  rearSlotPhoto.mockReset();
  trianglePhoto.mockReset();
  markedChin.mockReset();
  cavityPhoto.mockReset();
  rearPhoto.mockReset();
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

it("keeps the visible cavity wall in a straight-on view when the raised edge skews its rim normal", async () => {
  stubReliefRendering();
  const wall: SemanticReliefProposal = {
    id: 1, faceIndices: [30, 31], bbox: [.40, .30, .60, .40], point: [.50, .35],
    polygon: [[.40,.30],[.60,.30],[.60,.40],[.40,.40]], angles: [8, 15, 24], pixels: 200,
    surface: { rimAlignment: .87, insetFraction: .43, insetCoverage: 1 },
  };
  const trim: SemanticReliefProposal = {
    ...wall, id: 11, faceIndices: [40], bbox: [.30, .30, .41, .40], point: [.35, .35], pixels: 63,
    polygon: [[.30,.30],[.41,.30],[.41,.40],[.30,.40]],
    surface: { rimAlignment: .42, insetFraction: .12, insetCoverage: .68 },
  };
  const firstHit = new Int32Array(10000).fill(-1);
  for (let y = 30; y < 40; y++) firstHit.fill(30, y * 100 + 40, y * 100 + 60);
  const url = "data:image/jpeg;base64,AA==";
  const sourcePoint: Point = [.46,.37];
  const walls = { left: [18], right: [19], rear: [30, 31, 32],
    axes: { inward: [0, -1, 0], lateral: [1, 0, 0], up: [0, 0, 1] } as const };
  let physical = true;
  let registeredEnd = 41;
  let sourceDirection: [number, number] = [0, -1];
  let surplusObservation = false;
  const observed = { name: "Inner wall", profile: "recess-wall", image: 1, point: sourcePoint,
    targetPoint: wall.point };
  invoke.mockImplementation(async (method: string, args) => {
    if (method !== "observe_semantic_reliefs") return { id: args.ids[0], point: args.observation.point };
    return surplusObservation ? [observed, { ...observed, name: "Left inner wall", targetPoint: trim.point }] : [observed];
  });
  const suggest = () => suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" }, references: [{ dataUrl: url, view: "front" }],
    targetDataUrl: url, focus: "Find the recess inner wall", language: "en",
    viewpoints: [{ image: 1, towardCamera: sourceDirection }],
    cavityHosts: [{ start: 18, end: registeredEnd, image: 1, point: [.35,.4] }],
    partIds: new Map([[1, Array.from({ length: 23 }, (_, i) => i + 18)]]),
    reliefModel: async () => ({ proposals: [trim, wall], raster: { width: 100, height: 100, firstHit },
      cavity: { mesh: { vertices: [], faces: [] }, find: async () => physical ? walls : null } }),
  }, () => true);
  const [region] = await suggest();
  expect(region.faceIndices).toEqual([30, 31]);
  expect(region.evidence).toEqual({ image: 1, point: sourcePoint });
  physical = false;
  expect((await suggest())[0].faceIndices).toEqual([40]);
  physical = true;
  registeredEnd = 20;
  expect((await suggest())[0].faceIndices).toEqual([40]);
  registeredEnd = 41;
  sourceDirection = [1, 0];
  expect((await suggest())[0].faceIndices).toEqual([40]);
  sourceDirection = [0, -1];
  surplusObservation = true;
  expect((await suggest()).map(candidate => candidate.faceIndices)).toEqual([[30, 31]]);
  surplusObservation = false;
  firstHit.fill(-1);
  expect((await suggest())[0].faceIndices).toEqual([40]);
});

it("rechecks the registered cavity photo before using a wall reported in another view", async () => {
  stubReliefRendering();
  const wall: SemanticReliefProposal = {
    id: 1, faceIndices: [30, 31], bbox: [.4, .3, .6, .4], point: [.5, .35],
    polygon: [[.4,.3],[.6,.3],[.6,.4],[.4,.4]], angles: [8, 15, 24], pixels: 200,
    surface: { rimAlignment: .87, insetFraction: .43, insetCoverage: 1 },
  };
  const trim: SemanticReliefProposal = {
    ...wall, id: 11, faceIndices: [40], point: [.22, .74],
    surface: { rimAlignment: .42, insetFraction: .12, insetCoverage: .68 },
  };
  const firstHit = new Int32Array(10000).fill(-1);
  firstHit[35 * 100 + 50] = 30;
  firstHit[74 * 100 + 22] = 40;
  const front = { dataUrl: "data:image/jpeg;base64,AA==", view: "front" as const };
  const oblique = { dataUrl: "data:image/jpeg;base64,AQ==", view: "oblique" as const };
  const opposite = { dataUrl: "data:image/jpeg;base64,Ag==", view: "back" as const };
  const targetDataUrl = front.dataUrl;
  const focus = "Find the recess inner wall";
  const wrong = { name: "Inner wall", focus, profile: "recess-wall", image: 1, point: [.65,.32], targetPoint: null };
  const verified = { ...wrong, point: [.46,.37], targetPoint: wall.point };
  let physical = true;
  let confirmed = true;
  let supplementFindsWall = true;
  let observedInRegistered = false;
  let surplusObservations = false;
  invoke.mockImplementation(async (method: string, args) => {
    if (method === "observe_semantic_reliefs") {
      if (args.references.length > 1) return [
        observedInRegistered ? { ...verified, image: 2 } : wrong,
        ...(surplusObservations ? [
          { ...wrong, name: "Left inner wall" },
          { ...wrong, name: "Rear inner wall", image: 2, targetPoint: trim.point },
          { ...wrong, name: "Right inner wall" },
        ] : []),
      ];
      expect(args.references).toEqual([front]);
      return supplementFindsWall ? [verified] : [];
    }
    if (args.ids[0] === 11) return { id: 11, point: wrong.point };
    expect(args.reference).toEqual(front);
    expect(args.observation).toEqual({ ...verified, image: 2 });
    return confirmed ? { id: 1, point: [.47,.38] } : null;
  });
  const owner = Array.from({ length: 23 }, (_, i) => i + 18);
  const suggest = () => suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" },
    references: [oblique, front, opposite], targetDataUrl, focus, language: "en",
    viewpoints: [{ image: 3, towardCamera: [0, 1] }, { image: 2, towardCamera: [0, -1] }],
    cavityHosts: [2, 3].map(image => ({ start: 18, end: 41, image, point: [.35,.4] })),
    partIds: new Map([[1, owner]]),
    reliefModel: async () => ({ proposals: [trim, wall],
      raster: { width: 100, height: 100, firstHit, towardCamera: [0, -1, 0] },
      cavity: { mesh: { vertices: [], faces: [] }, find: async () => physical ? {
        left: [18], right: [19], rear: [30, 31, 32],
        axes: { inward: [0, -1, 0], lateral: [1, 0, 0], up: [0, 0, 1] },
      } : null },
    }),
  }, () => true);
  expect(await suggest()).toMatchObject([{ faceIndices: [30, 31], evidence: { image: 2, point: [.47,.38] } }]);
  expect(invoke.mock.calls.filter(([method]) => method === "observe_semantic_reliefs")).toHaveLength(2);

  invoke.mockClear();
  observedInRegistered = true;
  expect(await suggest()).toMatchObject([{ faceIndices: [30, 31] }]);
  expect(invoke.mock.calls.filter(([method]) => method === "observe_semantic_reliefs")).toHaveLength(1);

  observedInRegistered = false;
  physical = false;
  expect(await suggest()).toEqual([]);
  physical = true;
  confirmed = false;
  expect(await suggest()).toEqual([]);
  confirmed = true;
  supplementFindsWall = false;
  expect(await suggest()).toEqual([]);

  invoke.mockClear();
  supplementFindsWall = true;
  surplusObservations = true;
  expect(await suggest()).toMatchObject([{ faceIndices: [30, 31], evidence: { image: 2, point: [.47,.38] } }]);
  expect(invoke.mock.calls.filter(([method]) => method === "choose_semantic_relief").map(([, args]) => args.ids))
    .toEqual([[1]]);
  expect(invoke.mock.calls.filter(([method]) => method === "observe_semantic_reliefs")).toHaveLength(2);

  invoke.mockClear();
  observedInRegistered = true;
  expect(await suggest()).toMatchObject([{ faceIndices: [30, 31] }]);
  expect(invoke.mock.calls.filter(([method]) => method === "choose_semantic_relief").map(([, args]) => args.ids))
    .toEqual([[1]]);
  expect(invoke.mock.calls.filter(([method]) => method === "observe_semantic_reliefs")).toHaveLength(1);
});

it("requires a visible rear inverted triangle even when the same mesh region wins", async () => {
  stubReliefRendering();
  const triangle: SemanticReliefProposal = {
    id: 11, faceIndices: [30], bbox: [.47, .50, .55, .58], point: [.51, .53],
    polygon: [[.47,.50],[.55,.50],[.51,.58]], angles: [24], pixels: 600,
  };
  const url = "data:image/jpeg;base64,AA==";
  const initial: Point = [.50, .61];
  const chosen: Point = [.55, .65];
  const physical: Point = [.53, .58];
  let label = "Small inverted triangle";
  let profile = "triangle";
  invoke.mockImplementation(async (method: string) => method === "observe_semantic_reliefs"
    ? [{ name: label, profile, image: 1, point: initial, targetPoint: triangle.point }]
    : { id: 11, point: chosen });
  const suggest = (focus: string, view: "front" | "back" = "back") => suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" }, references: [{ dataUrl: url, view }],
    targetDataUrl: url, focus, language: "en", partIds: new Map([[5, [30]]]),
    reliefModel: async () => ({ proposals: [triangle],
      raster: { width: 100, height: 100, firstHit: new Int32Array(10000).fill(-1) } }),
  }, () => true);
  const focus = "Find the inverted triangle on the rear";
  trianglePhoto.mockResolvedValue(null);
  expect(await suggest(focus)).toEqual([]);
  expect(trianglePhoto).toHaveBeenCalledWith(url, [chosen, initial]);
  label = "Small triangle";
  expect(await suggest(focus)).toEqual([]);
  label = "Small inverted triangle";
  trianglePhoto.mockResolvedValue(physical);
  const [region] = await suggest(focus);
  expect(region.faceIndices).toEqual([30]);
  expect(region.evidence).toEqual({ image: 1, point: physical });
  expect(await suggest(focus, "front")).toEqual([]);
  expect(await suggest("Find the rear ribs. Exclude the inverted triangle.")).toEqual([]);
  const [ordinary] = await suggest("Find the small triangle");
  expect(ordinary.evidence.point).toEqual(chosen);

  profile = "recess";
  label = "中央小倒三角标记";
  const namedFocus = "识别白色盒身背面的中央小倒三角标记和横向凹槽。";
  trianglePhoto.mockResolvedValue(null);
  expect(await suggest(namedFocus)).toEqual([]);
  expect(invoke).toHaveBeenLastCalledWith("choose_semantic_relief", expect.objectContaining({
    observation: expect.objectContaining({ name: label, profile: "triangle" }),
  }));
  expect(trianglePhoto).toHaveBeenLastCalledWith(url, [chosen, initial]);
  trianglePhoto.mockResolvedValue(physical);
  expect((await suggest(namedFocus))[0].evidence.point).toEqual(physical);
  expect(await suggest("识别背面的横向凹槽。排除倒三角标记。")).toEqual([]);

  label = "Recess above the inverted triangle";
  trianglePhoto.mockClear();
  expect((await suggest(focus))[0].evidence.point).toEqual(chosen);
  expect(trianglePhoto).not.toHaveBeenCalled();
});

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

it("limits an authored rear-wall choice to the visible physical rear and uses an independent photo", async () => {
  stubReliefRendering();
  const rear: SemanticReliefProposal = {
    id: 3, faceIndices: [30], bbox: [.20, .3, .60, .60], point: [.41, .46],
    polygon: [[.20,.3],[.6,.3],[.6,.6],[.20,.6]], angles: [24], pixels: 600,
    surface: { rimAlignment: .31, insetFraction: .29, insetCoverage: .94 },
  };
  const mixed = { ...rear, id: 1, faceIndices: [30, 31], pixels: 900 };
  const firstHit = new Int32Array(10000).fill(-1);
  for (let row = 30; row < 60; row++) firstHit.fill(30, row * 100 + 20, row * 100 + 40);
  const choose = vi.fn(async (ids: number[]): Promise<{ id: number; point: number[] } | null> =>
    ({ id: ids[0], point: [.50, .38] }));
  const verify = vi.fn();
  rearPhoto.mockReset().mockResolvedValueOnce({ point: [.48, .37] }).mockResolvedValueOnce(null);
  invoke.mockImplementation(async (method: string, args) => method === "observe_semantic_reliefs"
    ? [{ name: "Rear inner wall", profile: "recess-wall", image: 1, point: [.51,.38], targetPoint: [.49,.40] }]
    : choose(args.ids));
  const first = "data:image/jpeg;base64,AA==";
  const second = "data:image/jpeg;base64,AQ==";
  const suggest = () => suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" },
    references: [{ dataUrl: first, view: "oblique" }, { dataUrl: second, view: "front" }],
    targetDataUrl: first, focus: "Find the rear inner wall", language: "en",
    partIds: new Map([[5, [29, 30, 31]]]), directImageSlots: [1, 2],
    viewpoints: [{ image: 2, towardCamera: [0, 1] }],
    cavityHosts: [{ image: 2, start: 29, end: 32, point: [.37, .36] }],
    verifyCavitySource: verify,
    reliefModel: async () => ({
      proposals: [mixed, rear], raster: { width: 100, height: 100, firstHit },
      cavity: { mesh: { vertices: [], faces: [] }, find: async () => ({
        left: [29], right: [31], rear: [30], axes: { lateral: [1,0,0], inward: [0,1,0], up: [0,0,1] },
      }) },
    }),
  }, () => true);
  expect((await suggest()).map(({ evidence, faceIndices }) => ({ evidence, faceIndices }))).toEqual([
    { evidence: { image: 2, point: [.48, .37] }, faceIndices: [30] },
  ]);
  expect(rearPhoto).toHaveBeenCalledWith(second, expect.objectContaining({ rearPoint: [.37, .36] }), verify);
  expect(choose.mock.calls).toEqual([[[3]]]);
  expect(await suggest()).toEqual([]);
  expect(choose).toHaveBeenCalledOnce();

  rearPhoto.mockResolvedValueOnce({ point: [.48, .37] });
  choose.mockImplementationOnce(async () => null);
  expect((await suggest()).map(({ faceIndices }) => faceIndices)).toEqual([[30]]);
  expect(choose.mock.calls).toEqual([[[3]], [[3]], [[3]]]);
});

it("checks authenticated alternative views for each requested side when the observation misses the wall", async () => {
  stubReliefRendering();
  const rear: SemanticReliefProposal = {
    id: 3, faceIndices: [30], bbox: [.2,.3,.6,.6], point: [.41,.46],
    polygon: [[.2,.3],[.6,.3],[.6,.6],[.2,.6]], angles: [24], pixels: 600,
    surface: { rimAlignment: .31, insetFraction: .29, insetCoverage: .94 },
  };
  const firstHit = new Int32Array(10000).fill(-1);
  for (let y = 30; y < 60; y++) {
    firstHit.fill(29, y * 100 + 5, y * 100 + 18);
    firstHit.fill(30, y * 100 + 20, y * 100 + 40);
    firstHit.fill(31, y * 100 + 61, y * 100 + 76);
  }
  const front = "data:image/jpeg;base64,AA==", oblique = "data:image/jpeg;base64,AQ==";
  const unrelated = "data:image/jpeg;base64,Ag==";
  rearPhoto.mockReset().mockResolvedValue({ point: [.51, .38] });
  cavityPhoto.mockReset().mockImplementation(async (image, options) =>
    image === oblique && options.host?.color === "#e8af08" && options.side === "right"
      ? { point: [.63,.48] } : null);
  invoke.mockImplementation(async (method: string, args) => method === "observe_semantic_reliefs"
    ? [{ name: "Rear inner wall", profile: "recess-wall", image: 1, point: [.51,.38] }]
    : { id: args.ids[0], point: [.51,.38] });
  const focus = "Find the left inner wall, rear inner wall, and right inner wall";
  const suggest = (start: number, instruction = focus) => suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" },
    references: [{ dataUrl: front, view: "front" }, { dataUrl: oblique, view: "oblique" },
      { dataUrl: unrelated, view: "oblique" }],
    targetDataUrl: front, focus: instruction, language: "en",
    partIds: new Map([[5, [29, 30, 31]]]), directImageSlots: [1, 2],
    viewpoints: [{ image: 1, towardCamera: [0, 1] }],
    cavityHosts: [{ image: 1, start, end: 32, point: [.37, .36], color: "#e8af08" }],
    verifyCavitySource: vi.fn(),
    reliefModel: async () => ({
      proposals: [rear], raster: { width: 100, height: 100, firstHit },
      cavity: { mesh: { vertices: [], faces: [] }, find: async () => ({
        left: [29], right: [31], rear: [30],
        axes: { lateral: [1,0,0], inward: [0,1,0], up: [0,0,1] },
      }) },
    }),
  }, () => true);
  expect((await suggest(29)).map(({ name, evidence, faceIndices }) => ({ name, evidence, faceIndices })))
    .toEqual(expect.arrayContaining([
      { name: "Rear inner wall", evidence: { image: 1, point: [.51, .38] }, faceIndices: [30] },
      { name: "Right inner wall", evidence: { image: 2, point: [.63, .48] }, faceIndices: [31] },
    ]));
  expect(cavityPhoto.mock.calls.every(([image]) => image === oblique)).toBe(true);
  cavityPhoto.mockClear();
  expect(await suggest(28)).toEqual([]);
  expect(cavityPhoto).not.toHaveBeenCalled();
  expect((await suggest(29, "Find the rear inner wall, avoid the right inner wall")).map(({ faceIndices }) => faceIndices))
    .toEqual([[30]]);
  expect(cavityPhoto).not.toHaveBeenCalled();
});

it("requires an archive-verifiable local fold before recovering an omitted side from a single photo", async () => {
  stubReliefRendering();
  const proposal: SemanticReliefProposal = {
    id: 3, faceIndices: [30], bbox: [.2,.3,.6,.6], point: [.41,.46],
    polygon: [[.2,.3],[.6,.3],[.6,.6],[.2,.6]], angles: [24], pixels: 600,
    surface: { rimAlignment: .31, insetFraction: .29, insetCoverage: .94 },
  };
  const firstHit = new Int32Array(10000).fill(-1);
  for (let y = 30; y < 60; y++) firstHit.fill(31, y * 100 + 61, y * 100 + 76);
  const url = "data:image/jpeg;base64,AA==";
  const verify = vi.fn().mockResolvedValue(true);
  const fold = { size: [150, 150] as [number, number], mask: "mask", point: [.63,.48] as Point };
  cavityPhoto.mockImplementation(async (image, options, check) =>
    options.host === "detect" && check && await check(image, fold) ? { point: fold.point } : null);
  invoke.mockImplementation(async (method: string, args) => method === "observe_semantic_reliefs"
    ? [] : { id: args.ids[0], point: [.61,.43] });
  const suggest = (directImageSlots: number[], focus = "Only find the right inner wall") => suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" }, references: [{ dataUrl: url, view: "oblique" }],
    targetDataUrl: url, focus, language: "en", partIds: new Map([[5, [29, 30, 31]]]), directImageSlots,
    verifyCavitySource: verify,
    reliefModel: async () => ({
      proposals: [proposal], raster: { width: 100, height: 100, firstHit },
      cavity: { mesh: { vertices: [], faces: [] }, find: async () => ({
        left: [29], right: [31], rear: [30],
        axes: { lateral: [1,0,0], inward: [0,1,0], up: [0,0,1] },
      }) },
    }),
  }, () => true);
  expect((await suggest([1])).map(({ name, evidence, faceIndices }) => ({ name, evidence, faceIndices }))).toEqual([
    { name: "Right inner wall", evidence: { image: 1, point: fold.point }, faceIndices: [31] },
  ]);
  expect(verify).toHaveBeenCalledWith(url, fold);
  verify.mockResolvedValue(false);
  expect(await suggest([1])).toEqual([]);
  verify.mockClear();
  expect(await suggest([])).toEqual([]);
  expect(await suggest([1], "Find the recess")).toEqual([]);
  expect(verify).not.toHaveBeenCalled();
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

it("reuses a private verified rear frame across both rib banks and keeps excluded anchors out of the result", async () => {
  stubReliefRendering();
  const slot: SemanticReliefProposal = {
    id: 21, faceIndices: [30], bbox: [.39,.29,.63,.31], point: [.51,.30],
    polygon: [[.39,.29],[.63,.29],[.63,.31],[.39,.31]], angles: [24], pixels: 120,
    surface: { rimAlignment: .99, insetFraction: .08, insetCoverage: .9 },
  };
  const shield: SemanticReliefProposal = {
    ...slot, id: 22, faceIndices: [31], bbox: [.45,.52,.56,.64], point: [.51,.57],
    polygon: [[.45,.52],[.56,.52],[.56,.64],[.45,.64]],
    surface: { rimAlignment: .99, insetFraction: -.03, insetCoverage: 0 },
  };
  const ledge: SemanticReliefProposal = {
    ...shield, id: 23, faceIndices: [32], bbox: [.39,.59,.63,.67], point: [.52,.61],
    polygon: [[.39,.59],[.63,.59],[.63,.67],[.39,.67]],
    surface: { rimAlignment: .90, insetFraction: .002, insetCoverage: .43 },
  };
  const ribs = [
    { ...slot, id: 501, faceIndices: [33], side: "left" as const, lineCount: 7 },
    { ...slot, id: 502, faceIndices: [34], side: "right" as const, lineCount: 7 },
  ];
  const firstHit = new Int32Array(10000).fill(-1);
  firstHit[30 * 100 + 51] = 30;
  firstHit[53 * 100 + 51] = 31;
  const url = "data:image/jpeg;base64,AA==";
  const other = "data:image/jpeg;base64,AQ==";
  const focus = "Only identify the rear horizontal slot floor and left and right slanted rib banks. Exclude the central shield.";
  const camera: [number, number, number] = [0, 1, 0];
  const bottom = { name: "Rear horizontal slot floor", profile: "slot", image: 1, point: [.51,.42], targetPoint: slot.point };
  const central = { name: "Raised central shield", profile: "panel", image: 1, point: [.51,.62], targetPoint: shield.point };
  let rejectShield = false;
  let reversedEvidence = false;
  let wrongSlot = false;
  let anchorsMissing = false;
  let confuseLedge = false;
  let driftFromShield = false;
  let excludeSlot = false;
  let omitSlotAnchor = false;
  let mislocatedPublicSlot = false;
  const calls = vi.fn();
  invoke.mockImplementation(async (method: string, args) => {
    if (method === "observe_semantic_reliefs") {
      if (args.focus === focus || args.focus.endsWith("and the horizontal slot floor.")) return [
          mislocatedPublicSlot ? { ...bottom, point: [.24, .5] } : bottom,
          { ...bottom, name: "Narrow slot floor immediately above the central shield", profile: "recess" },
          { ...central, name: "Central raised panel" },
          { name: "Left slanted ribs", profile: "strip", image: 1, point: [.31,.54] },
          { name: "Right slanted ribs", profile: "strip", image: 1, point: [.72,.54] },
        ];
      calls(args.references);
      if (anchorsMissing) {
        if (args.focus.includes("only the raised shield")) return [central];
        if (args.focus.includes("only the solid floor") && !omitSlotAnchor) return [bottom];
        return [];
      }
      return [bottom, central];
    }
    const name = args.observation.name as string;
    if (name.includes("above the central shield")) return { id: 22, point: central.point };
    if (args.observation.profile === "slot") return { id: 21, point: wrongSlot && args.observation.focus === focus ? [.51,.30] : bottom.point };
    if (/shield|raised panel/i.test(name)) return rejectShield ? null : {
      id: confuseLedge && args.ids.includes(23) ? 23 : 22,
      point: reversedEvidence ? [.51,.38] : driftFromShield ? [.51,.74] : central.point,
    };
    return { id: name.startsWith("Left") ? 501 : 502, point: args.observation.point };
  });
  ribPhoto.mockImplementation(async (_photo, options) => options.frame.upper[1] === .42
    ? { point: options.side === "left" ? [.31,.54] : [.72,.54] } : null);
  const verify = vi.fn();
  const suggest = (registered = true, verifySlot = false) => suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" },
    references: [{ dataUrl: url, view: "back" }, { dataUrl: other, view: "oblique" }],
    targetDataUrl: url, focus: excludeSlot
      ? "Only identify the rear left and right slanted rib banks. Exclude the central shield and the horizontal slot floor."
      : focus, language: "en",
    viewpoints: registered ? [{ image: 1, towardCamera: [0,1] }] : [],
    ...(verifySlot ? { verifyRearSlotSource: verify } : {}),
    partIds: new Map([[5, [30,31,33,34]]]),
    reliefModel: async () => ({
      proposals: [slot, shield, ledge], raster: { width: 100, height: 100, firstHit, towardCamera: camera },
      ribGroups: async () => ribs,
    }),
  }, () => true);
  expect((await suggest()).map(x => x.faceIndices)).toEqual([[30],[33],[34]]);
  expect(calls.mock.calls).toEqual([[[{ dataUrl: url, view: "back" }]]]);
  calls.mockClear();
  expect((await suggest(false)).map(x => x.faceIndices)).toEqual([[30]]);
  expect(calls).not.toHaveBeenCalled();
  rejectShield = true;
  expect((await suggest()).map(x => x.faceIndices)).toEqual([[30]]);
  rejectShield = false;
  reversedEvidence = true;
  expect((await suggest()).map(x => x.faceIndices)).toEqual([[30]]);
  reversedEvidence = false;
  wrongSlot = true;
  expect((await suggest()).map(x => x.faceIndices)).toEqual([[30],[33],[34]]);
  rearSlotPhoto.mockResolvedValue({ point: [.51,.42] });
  const corrected = await suggest(true, true);
  expect(corrected[0].evidence).toEqual({ image: 1, point: [.51,.42] });
  expect(rearSlotPhoto.mock.calls).toEqual([[url, { hint: bottom.point, panel: central.point }, verify]]);
  rearSlotPhoto.mockResolvedValue(null);
  expect(await suggest(true, true)).toEqual([]);
  anchorsMissing = true;
  rearSlotPhoto.mockResolvedValue({ point: [.51,.42] });
  expect((await suggest(true, true)).map(x => x.faceIndices)).toEqual([[30],[33],[34]]);
  confuseLedge = true;
  expect((await suggest(true, true)).map(x => x.faceIndices)).toEqual([[30],[33],[34]]);
  driftFromShield = true;
  rearSlotPhoto.mockImplementation(async (_photo, options) => options.panel[1] === .62 ? { point: [.51,.42] } : null);
  expect((await suggest(true, true)).map(x => x.faceIndices)).toEqual([[30],[33],[34]]);
  excludeSlot = true;
  expect((await suggest(true, true)).map(x => x.faceIndices)).toEqual([[33],[34]]);
  omitSlotAnchor = true;
  expect((await suggest(true, true)).map(x => x.faceIndices)).toEqual([[33],[34]]);
  rearSlotPhoto.mockResolvedValue(null);
  expect(await suggest(true, true)).toEqual([]);
  excludeSlot = false;
  anchorsMissing = false;
  driftFromShield = false;
  mislocatedPublicSlot = true;
  rearSlotPhoto.mockImplementation(async (_photo, options) => options.hint?.[0] === .51 ? { point: [.51,.42] } : null);
  const correctedPublic = await suggest(true, true);
  expect(correctedPublic.map(x => x.faceIndices)).toEqual([[30],[33],[34]]);
  expect(correctedPublic[0].evidence).toEqual({ image: 1, point: [.51,.42] });
});

async function recognizeBracket(
  observed: Point, returned: Point, profile = "panel", separateVisiblePanel: boolean | "outside" | "other-photo" | "disjoint-alias" | "disjoint-independent" = false,
  focus = "Find the continuous molded front panel",
  bracketKind?: "upper" | "lower",
  selectedBracketOption = 8,
  retryReturned?: Point,
  options: { name?: string; geometry?: "without-source" | "unavailable"; seatFixture?: boolean;
    verifiedAnchor?: boolean; markedReply?: Point; markedName?: string; initialEmpty?: boolean } = {},
) {
  stubReliefRendering();
  const fallback: SemanticReliefProposal = {
    id: 7, faceIndices: [30], bbox: options.seatFixture ? [.4, .3, .6, .6] : [.25, .3, .65, .5], point: [.43, .39],
    polygon: [[.25, .3], [.65, .3], [.65, .5], [.25, .5]], angles: [24], pixels: 30,
  };
  const disjoint = separateVisiblePanel === "disjoint-alias" || separateVisiblePanel === "disjoint-independent";
  const secondaryName = separateVisiblePanel === "disjoint-alias" ? "Right molded front panel" :
    separateVisiblePanel === "disjoint-independent" ? "Drain rim" : "Mounting surface";
  const seen: number[][] = [];
  invoke.mockImplementation(async (method: string, args) => {
    if (method === "observe_semantic_reliefs" && args.references[0].dataUrl.endsWith("Ag==")) {
      return options.markedReply ? [{ name: options.markedName ?? "White chin rim", image: 1,
        point: options.markedReply, targetPoint: [.43, .39], profile: "panel" }] : [];
    }
    if (method === "observe_semantic_reliefs" && options.initialEmpty) return [];
    if (method === "observe_semantic_reliefs") return [
      { name: options.name ?? "Molded front panel", focus, image: 1, point: observed, targetPoint: [.43, .39], profile },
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
    if (options.seatFixture) return y >= 3 && y < 6 && x > 0 && x < 9 ? (x === 4 || x === 5 ? 30 : 31) : -1;
    return y >= 3 && y < 6 && x >= 2 && x < 7 ? (x < 5 ? 30 : 31) : -1;
  });
  const candidates = await suggestSemanticReliefs({
    config: { endpoint: "", model: "", apiKey: "" },
    references: separateVisiblePanel === "other-photo" || disjoint
      ? [{ dataUrl: url, view: "front" }, { dataUrl: url, view: "oblique" }]
      : [{ dataUrl: url, view: "front" }],
    targetDataUrl: url, focus, language: "en",
    partIds: new Map([[5, [30, 31, 32]]]),
    bracketReliefs: options.geometry === "unavailable" ? [] : [{
      kind: bracketKind, faces: disjoint ? [30, 31] : [30, 31, 32],
      sources: options.geometry === "without-source" ? [] : [
      { image: 1, point: [.45, .44], size: [10, 10], bounds: [3, 4, 4, 1], compatibleMask: "Dw==",
        verifiedAnchor: options.verifiedAnchor },
      ],
    }],
    reliefModel: async () => ({ proposals: [fallback,
      ...(disjoint ? [{
        ...fallback, id: 9, bbox: [.6, .7, 1, 1] as SemanticReliefProposal["bbox"],
        point: [.8, .85] as Point, faceIndices: [32],
      }] : []),
      ...(options.seatFixture ? [{ ...fallback, id: 6, bbox: [.1, .3, .9, .6] as SemanticReliefProposal["bbox"], faceIndices: [30, 31] }] : []),
    ], raster: { width: 10, height: 10, firstHit } }),
  }, () => true);
  return { candidates, seen };
}

it("recovers a missed complete chin using an authenticated marked source and an exact atlas choice", async () => {
  markedChin.mockResolvedValue({ dataUrl: "data:image/jpeg;base64,Ag==",
    intoCrop: () => [.5, .5], intoOriginal: () => [.48, .44] });
  const focus = "Only identify the complete white chin rim below the dark W trim. Exclude the dark trim.";
  const valid = { name: "White chin rim", verifiedAnchor: true, markedReply: [.52,.50] as Point };
  const recovered = await recognizeBracket([.45,.75], [.61,.45], "panel", false, focus, "lower", 8, undefined, valid);
  expect(recovered.seen).toEqual([[8, 7]]);
  expect(recovered.candidates.map(({ name, faceIndices, evidence }) => ({ name, faceIndices, evidence }))).toEqual([
    { name: "White chin rim", faceIndices: [30,31], evidence: { image: 1, point: [.45,.44] } },
  ]);
  const empty = await recognizeBracket([.45,.75], [.61,.45], "panel", false, focus, "lower", 8, undefined,
    { ...valid, initialEmpty: true });
  expect(empty.candidates).toHaveLength(1);
  const chooserPinDrift = await recognizeBracket([.45,.75], [.61,.75], "panel", false, focus, "lower", 8, undefined, valid);
  expect(chooserPinDrift.candidates.map(candidate => candidate.evidence.point)).toEqual([[.45, .44]]);
  const nearbyMark = await recognizeBracket([.45,.75], [.61,.45], "panel", false, focus, "lower", 8, undefined,
    { ...valid, markedReply: [.51, .61] });
  expect(nearbyMark.candidates).toHaveLength(1);
  for (const changes of [
    { verifiedAnchor: false }, { markedName: "Dark W trim" },
    { markedName: "Dark W trim above the white chin rim" }, { markedReply: [.4,.4] as Point },
  ]) {
    const rejected = await recognizeBracket([.45,.75], [.61,.45], "panel", false, focus, "lower", 8, undefined,
      { ...valid, ...changes });
    expect(rejected).toEqual({ candidates: [], seen: [] });
  }
  const wrongAtlas = await recognizeBracket([.45,.75], [.61,.45], "panel", false, focus, "lower", 7, undefined, valid);
  expect(wrongAtlas.candidates).toEqual([]);
  markedChin.mockClear();
  const other = "Only identify the complete dark W trim above the white chin rim. Exclude the white chin rim.";
  await recognizeBracket([.45,.75], [.61,.45], "panel", false, other, "lower", 8, undefined, valid);
  expect(markedChin).not.toHaveBeenCalled();
});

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

it.each([
  ["upper", "识别白色模塑眉框与中央徽块座可见白色实体表面。排除白色下颌。", "左侧白色眉框"],
  ["lower", "只识别黑色面罩下方白色下颌折缘完整可见白色实体面。排除上方眉框。", "白色下颌折缘"],
] as const)("requires source and model agreement for a named complete %s on eligible geometry", async (kind, focus, name) => {
  const missing = await recognizeBracket([.35, .45], [.61, .45], "panel", false, focus, kind, 8, undefined,
    { name, geometry: "without-source" });
  expect(missing).toEqual({ candidates: [], seen: [] });
  const offSource = await recognizeBracket([.35, .75], [.61, .45], "strip", false, focus, kind, 8, undefined, { name });
  expect(offSource).toEqual({ candidates: [], seen: [] });
  const rejected = await recognizeBracket([.35, .45], [.61, .75], "panel", false, focus, kind, 8, undefined, { name });
  expect(rejected).toEqual({ candidates: [], seen: [[8, 7]] });
  const grounded = await recognizeBracket([.35, .45], [.61, .45], "panel", false, focus, kind, 8, undefined, { name });
  expect(grounded.candidates.map(({ faceIndices }) => faceIndices)).toEqual([[30, 31]]);
});

it("keeps independent parts, local patches and generic assemblies on the regular path", async () => {
  const mixed = await recognizeBracket([.35, .45], [.61, .45], "panel", "disjoint-independent",
    "Find the complete molded brow frame and the drain rim", "upper", 10, undefined,
    { name: "Left brow frame", geometry: "without-source" });
  expect(mixed.candidates.map(({ name, accepted }) => [name, accepted])).toEqual([["Drain rim", true]]);
  const local = await recognizeBracket([.35, .45], [.61, .45], "panel", false,
    "Only identify the small left patch of the brow frame", "upper", 8, undefined,
    { name: "Left brow frame", geometry: "without-source" });
  const generic = await recognizeBracket([.35, .45], [.61, .45], "panel", false,
    "Find the complete molded brow frame", "upper", 8, undefined,
    { name: "Left brow frame", geometry: "unavailable" });
  expect(local.candidates[0]?.faceIndices).toEqual([30]);
  expect(generic.candidates[0]?.faceIndices).toEqual([30]);
});

it("cannot use a different bracket kind to complete explicitly named whole geometry", async () => {
  const lower = await recognizeBracket([.35, .45], [.61, .45], "panel", false,
    "Find the complete brow frame", "lower", 8, undefined,
    { name: "White brow frame" });
  expect(lower.candidates.map(({ faceIndices }) => faceIndices)).toEqual([[30]]);
  expect(lower.seen).toEqual([[7]]);
});

it.each([
  ["upper", "Only identify the complete brow frame and central badge seat", "White molded bar", "panel"],
  ["upper", "只识别完整白色眉框与中央徽块座。排除下颌。", "白色横条", "strip"],
  ["lower", "只识别黑色面罩和深色条下方的完整白色下颌折缘", "白色饰条", "strip"],
  ["upper", "Find the complete brow frame", "White brow frame", "triangle"],
] as const)("rejects loose names or profiles for an expressly single complete %s", async (kind, focus, name, profile) => {
  const result = await recognizeBracket([.35, .45], [.61, .45], profile, false, focus, kind, 8, undefined,
    { name, geometry: "without-source" });
  expect(result).toEqual({ candidates: [], seen: [] });
});

it.each([
  "Only identify the complete molded brow frame and the drain rim",
  "Only identify the drain rim and the complete molded brow frame",
  "Only identify the complete molded brow frame. Also identify the drain rim",
])("preserves an independently requested geometry when the focus begins with only", async focus => {
  const result = await recognizeBracket([.35, .45], [.61, .45], "panel", "disjoint-independent",
    focus, "upper", 10, undefined, { name: "Left brow frame", geometry: "without-source" });
  expect(result.candidates.map(({ name, accepted }) => [name, accepted])).toEqual([["Drain rim", true]]);
});

it.each([undefined, "without-source"] as const)(
  "can't turn another request into a complete or partial excluded bracket (%s)",
  async geometry => {
    const result = await recognizeBracket([.35, .45], [.61, .45], "panel", "disjoint-independent",
      "Find the drain lip and the entire drain rim. Exclude the white brow frame and central badge seat.",
      "upper", 10, undefined, { name: "Drain lip", geometry });
    expect(result.candidates.map(({ name, faceIndices }) => [name, faceIndices]))
      .toEqual([["Drain rim", [32]]]);
  },
);

it.each([
  ["只识别白色眉框中央的完整徽块座。排除绿色徽块。", "白色徽块座"],
  ["只识别完整中央徽块座（位于白色眉框中央，排除绿色徽块）。", "中央徽块座"],
  ["Only identify the complete badge seat within the white brow frame.", "White badge seat"],
  ["只识别中央徽块座的白色小面。排除两侧眉框和绿色徽块。", "中央白色小面"],
] as const)("retains only the narrow seat inside the contextual brow (%s)", async (focus, name) => {
  for (const geometry of [undefined, "without-source"] as const) {
    const result = await recognizeBracket([.35, .45], [.61, .45], "panel", false, focus, "upper", 8, undefined,
      { name, geometry, seatFixture: true });
    expect(result.seen).toEqual([[7]]);
    expect(result.candidates.map(({ faceIndices }) => faceIndices)).toEqual([[30]]);
  }
});

it.each([
  "只识别完整白色眉框与中央徽块座。排除绿色徽块。",
  "Only identify the complete badge seat. Also identify the complete brow frame.",
])("still verifies the exact parent when the scope requests the complete brow and seat together (%s)", async focus => {
  const result = await recognizeBracket([.35, .45], [.61, .45], "panel", false,
    focus, "upper", 8, undefined,
    { name: "白色徽块座", seatFixture: true });
  expect(result.candidates.map(({ faceIndices }) => faceIndices)).toEqual([[30, 31]]);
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
