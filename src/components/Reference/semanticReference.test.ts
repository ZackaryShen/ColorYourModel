import { expect, it, vi } from "vitest";
import { bindSemanticRegions, parseSemanticAnalysis, partitionSemanticCandidates, mergeRegisteredAssembly, recoverRegisteredWholeName } from "./semanticReference";
import { invoke } from "@tauri-apps/api/core";
import type { Point } from "./referenceGeometry";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));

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

it("names a certified dark whole part without inheriting a photographed detail's label or point", async () => {
  const references = [{ dataUrl: "photo", view: "front" as const }];
  const target = { parts: new Map([[7,[42,43]]]), wholePartIds: new Set([7]) };
  const witness = { start: 42, end: 44, image: 1, point: [.4,.5] as Point, color: "#191817",
    confidence: .9, sourceRegion: { size: [8,8] as [number,number], bounds: [0,0,8,8] as [number,number,number,number],
      mask: "//////////8=" } };
  const [detail] = parseSemanticAnalysis(result(proposal("Orange eye", [7], contour)), new Set([7]), 1).regions;
  const config = { endpoint: "", model: "", apiKey: "" };
  const request = { config, references, targetDataUrl: "locked", target, witnesses: [witness],
    regions: [detail], language: "en" };
  vi.mocked(invoke).mockReset().mockResolvedValueOnce({ name: "Black angular visor", point: [.43,.52] });

  expect(await recoverRegisteredWholeName(request)).toEqual({
    name: "Black angular visor", kind: "part", color: "#191817", evidence: { image: 1, point: witness.point },
    partIds: [7], contour: [], anchor: null,
  });
  expect(invoke).toHaveBeenCalledTimes(1);

  vi.mocked(invoke).mockResolvedValueOnce({ name: "Orange eye", point: [.43,.52] });
  expect(await recoverRegisteredWholeName(request)).toBeUndefined();
  vi.mocked(invoke).mockResolvedValueOnce({ name: "Black angular visor", point: [.01,.01] });
  expect(await recoverRegisteredWholeName(request)).toBeUndefined();

  vi.mocked(invoke).mockClear();
  const [known] = parseSemanticAnalysis(result(proposal("Black angular visor", [7])), new Set([7]), 1).regions;
  expect(await recoverRegisteredWholeName({ ...request, regions: [known] })).toBeUndefined();
  expect(await recoverRegisteredWholeName({ ...request, target: { ...target, wholePartIds: new Set<number>() } })).toBeUndefined();
  expect(await recoverRegisteredWholeName({ ...request, witnesses: [{ ...witness, sourceRegion: undefined }] })).toBeUndefined();
  expect(invoke).not.toHaveBeenCalled();

  const mappedDecoration = { ...detail, name: "黑色眼部面板上的橙色眼部图案" };
  expect(await recoverRegisteredWholeName({ ...request, regions: [mappedDecoration], filledProfile: true }))
    .toMatchObject({ name: "黑色眼部面板", kind: "part", evidence: { image: 1, point: witness.point }, partIds: [7] });
  expect(invoke).not.toHaveBeenCalled();
  vi.mocked(invoke).mockResolvedValueOnce(null);
  const differentPhoto = { ...mappedDecoration, evidence: { ...mappedDecoration.evidence, image: 2 } };
  expect(await recoverRegisteredWholeName({ ...request, regions: [differentPhoto], filledProfile: true })).toBeUndefined();
  expect(invoke).toHaveBeenCalledTimes(1);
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

it("replaces a contradicted whole-part color label with its verified photo evidence", () => {
  const target = { parts: new Map([[2, [692, 693]]]), wholePartIds: new Set([2]) };
  const modelClaim = { ...proposal("前部左侧粉色分层块状部件", [2]), color: "#F2A7C3",
    evidence: { image: 1, point: [.14, .66] } };
  const [region] = parseSemanticAnalysis(result(modelClaim), new Set([2]), 3).regions;
  const sample = { start: 692, end: 694, image: 3, point: [.1578947, .6390977] as Point,
    color: "#00600b", confidence: .99 };
  const run = (name = region.name, color = sample.color) =>
    mergeRegisteredAssembly([{ ...region, name }], [{ ...sample, color }], target, id => "装配零件 " + id, 3)[0];

  expect(run()).toEqual({ ...region, name: "装配零件 2", color: sample.color,
    evidence: { image: sample.image, point: sample.point } });
  expect(run("Pink layered piece").name).toBe("装配零件 2");
  expect(run("Side guard").name).toBe("Side guard");
  expect(run("Green and pink accent").name).toBe("Green and pink accent");
  expect(run(region.name, "#B889A3").name).toBe(region.name);
  expect(run(region.name, "#74887F").name).toBe(region.name);
});

it("requires appearance evidence on a registered side even when AI assigns the correct part", () => {
  const target = { parts: new Map([[2, [692, 693]], [3, [694, 695]]]), wholePartIds: new Set([2, 3]) };
  const [claim] = parseSemanticAnalysis(result({
    ...proposal("Yellow front guard", [2, 3]), color: "#DCAD16",
  }), new Set([2, 3]), 1).regions;
  const scoped = [{ start: 692, end: 694, images: [claim.evidence.image] }];
  const witness = { ...scoped[0], image: claim.evidence.image, point: [.16, .64] as Point,
    color: "#000a60", confidence: .38 };
  const name = (id: number, label?: string) => label === "registered-side" ? `Side part ${id}` : `Part ${id}`;

  expect(mergeRegisteredAssembly([claim], [], target, name, 1, [], [], scoped))
    .toEqual([{ ...claim, partIds: [3] }]);
  expect(mergeRegisteredAssembly([claim], [witness], target, name, 1, [], [], scoped)).toEqual([
    { ...claim, partIds: [3] },
    { name: "Side part 2", kind: "part", color: witness.color,
      evidence: { image: witness.image, point: witness.point }, partIds: [2], contour: [], anchor: null },
  ]);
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


it("requires an independent source for a compact assembly part even when other parts have witnesses", () => {
  const regions = parseSemanticAnalysis(result(
    { ...proposal("白色前面板", [1]), color: "#F2F2F2", evidence: { image: 1, point: [.65, .56] } },
    { ...proposal("侧面绿色竖直连接件", [3]), evidence: { image: 1, point: [.176, .736] } },
  ), new Set([1, 3]), 2).regions;
  const target = { parts: new Map([[1, [0, 1]], [3, [2, 3, 4]]]), wholePartIds: new Set([1, 3]) };
  const side = { start: 2, end: 5, image: 1, point: [.194, .734] as Point, color: "#229047", confidence: .99 };
  const lockedBadge = [{ start: 0, end: 2, images: [1] }];
  const fallbackLabel = (id: number) => `Assembly part ${id}`;
  expect(mergeRegisteredAssembly(regions, [side], target, fallbackLabel, 2, lockedBadge)).toEqual([
    { ...regions[1], color: side.color, evidence: { image: side.image, point: side.point } },
  ]);
  expect(mergeRegisteredAssembly(regions, [], target, fallbackLabel, 2, lockedBadge)).toEqual([regions[1]]);
  expect(mergeRegisteredAssembly(regions, [], target, fallbackLabel, 2)).toEqual(regions);
});

it("splits an unverified compact part from a model material group while keeping a distinct evidenced label", () => {
  const group = { ...proposal("Side material", [1, 3]), kind: "material" as const };
  const green = { ...proposal("Green forehead badge", [1]), color: "#078634", evidence: { image: 1, point: [.494, .49] } };
  const regions = parseSemanticAnalysis(result(group, green), new Set([1, 3]), 1).regions;
  const target = { parts: new Map([[1, [0, 1]], [3, [2, 3, 4]]]), wholePartIds: new Set([1, 3]) };
  const compact = { start: 0, end: 2, image: 1, point: [.497, .49] as Point, color: "#078634", confidence: .4,
    compactBounds: [.481, .463, .515, .518] as [number, number, number, number] };
  const fallbackLabel = (id: number) => `Assembly part ${id}`;
  const compactRange = [{ start: 0, end: 2, images: [1] }];
  const side = { ...regions[0], partIds: [3] };
  expect(mergeRegisteredAssembly(regions, [], target, fallbackLabel, 1, compactRange)).toEqual([side]);
  expect(mergeRegisteredAssembly(regions, [compact], target, fallbackLabel, 1, compactRange)).toEqual([
    side,
    { ...regions[1], evidence: { image: 1, point: compact.point }, color: compact.color },
  ]);
});


it("keeps an ordinary recolor from a photo outside the authenticated compact evidence scope", () => {
  const regions = parseSemanticAnalysis(result(
    proposal("White front panel", [1]),
    { ...proposal("User-specified blue on the front piece", [1]), kind: "material", color: "#3575C2",
      evidence: { image: 2, point: [.485, .49] } },
  ), new Set([1]), 2).regions;
  const target = { parts: new Map([[1, [0, 1]]]), wholePartIds: new Set([1]) };
  expect(mergeRegisteredAssembly(regions, [], target, String, 2, [{ start: 0, end: 2, images: [1] }]))
    .toEqual([regions[1]]);
});

it("describes a verified green compact part if the model missed its name", () => {
  const target = { parts: new Map([[1, [0, 1]]]), wholePartIds: new Set([1]) };
  const compact = { start: 0, end: 2, image: 2, point: [.4976923, .49] as Point, color: "#078634",
    confidence: .26535, compactBounds: [.48, .463, .515, .52] as [number, number, number, number] };
  const fallbackLabel = (id: number, color?: "green") => color === "green" ? "Small green part" : `Assembly part ${id}`;
  const authRange = [{ start: 0, end: 2, images: [2] }];
  const run = (witness: typeof compact, ranges = authRange) =>
    mergeRegisteredAssembly([], [witness], target, fallbackLabel, 2, ranges)[0]?.name;
  expect(run(compact)).toBe("Small green part");
  expect(run({ ...compact, color: "#7B8D82" })).toBe("Assembly part 1");
  expect(run({ ...compact, color: "#D63B29" })).toBe("Assembly part 1");
  expect(run({ ...compact, compactBounds: [.01, .02, .04, .07] })).toBe("Assembly part 1");
  expect(run(compact, [{ ...authRange[0], images: [1] }])).toBe("Assembly part 1");
});

it("lets the compact source select a grounded repeat of a model label without duplicating generic candidates", () => {
  const label = "绿色小指示灯";
  const parsed = parseSemanticAnalysis(result(
    { ...proposal(label, [1]), color: "#F2F2F0", evidence: { image: 1, point: [.47, .49] } },
    { ...proposal("面部绿色涂装小方块", [1], contour), color: "#FFFFFF", evidence: { image: 1, point: [.5, .46] } },
    { ...proposal(label, [1], contour), color: "#2E8B2E", evidence: { image: 1, point: [.49, .48] } },
  ), new Set([1]), 1);
  const target = { parts: new Map([[1, [0, 1]]]), wholePartIds: new Set([1]) };
  const compact = { start: 0, end: 2, image: 1, point: [.498, .49] as Point, color: "#088634", confidence: .265,
    compactBounds: [.48, .463, .515, .52] as [number, number, number, number] };
  const compactRanges = [{ start: 0, end: 2, images: [1] }];
  expect(parsed.regions.map(region => region.name)).toEqual([label, "面部绿色涂装小方块"]);
  const selected = mergeRegisteredAssembly(parsed.regions, [compact], target, String, 1, compactRanges, parsed.duplicateRegions);
  expect(selected.filter(region => region.kind === "part")).toMatchObject([{ name: label }]);
  expect(mergeRegisteredAssembly(parsed.regions, [], target, String, 1, [], parsed.duplicateRegions)).toEqual(parsed.regions);
});

it("uses a measured yellow recessed top description only for that whole part", () => {
  const lidClaim = { ...proposal("顶部黄色装甲盖", [1]), color: "#EEAE10" };
  const capClaim = { ...proposal("黄色端帽", [4]), color: "#EEAE10" };
  const precise = { ...proposal("顶部黄色带肋条盒盖", [1]), color: "#EEAE10" };
  const [lid, cap, namedLid] = parseSemanticAnalysis(result(lidClaim, capClaim, precise), new Set([1, 4]), 3).regions;
  const target = { parts: new Map([[1, [0, 1]], [4, [2, 3]]]), wholePartIds: new Set([1, 4]) };
  const photo = { start: 0, end: 2, image: 1, point: [.39, .364] as Point, color: "#e5af05", confidence: .786,
    recessedTop: true };
  const similarCap = { ...photo, start: 2, end: 4, recessedTop: false };
  const fallback = (id: number, description?: "recessed-yellow-top") => description === "recessed-yellow-top"
    ? "顶部黄色带槽部件" : `装配零件 ${id}`;
  const expected = ["顶部黄色带槽部件", "黄色端帽"];
  const run = (regions = [lid, cap], witnesses = [photo, similarCap]) =>
    mergeRegisteredAssembly(regions, witnesses, target, fallback, 3).map(region => region.name);
  expect(run()).toEqual(expected);
  expect(run([lid, cap], [photo, { ...photo, image: 3 }, similarCap])).toEqual(expected);
  expect(run([cap]).sort()).toEqual([...expected].sort());
  expect(run([namedLid, cap])).toEqual(["顶部黄色带肋条盒盖", "黄色端帽"]);
  expect(run([lid, cap], [{ ...photo, color: "#D64B27" }, similarCap])).toEqual(["顶部黄色装甲盖", "黄色端帽"]);
  expect(run([lid, cap], [{ ...photo, end: 1 }, similarCap])).toEqual(["顶部黄色装甲盖", "黄色端帽"]);
});

it("preserves a reviewed whole-part point only inside its native material component", () => {
  const target = { parts: new Map([[1, [0, 1]], [2, [2, 3]]]), wholePartIds: new Set([1, 2]) };
  const [region] = parseSemanticAnalysis(result({ ...proposal("Pink guard", [1]),
    color: "#EC879C", evidence: { image: 1, point: [.30, .30] } }), new Set([1, 2]), 2).regions;
  // Three by three native material core within a larger region with unobserved pixels.
  const size = [11, 11] as [number, number];
  const bounds = [1, 1, 7, 7] as [number, number, number, number];
  const bits = new Uint8Array(7);
  for (let y = 1; y < 4; y++) for (let x = 1; x < 4; x++) {
    const bit = y * bounds[2] + x;
    bits[bit >> 3] |= 1 << (bit & 7);
  }
  const original = { image: 1, point: [.35, .56] as Point };
  const witness = { start: 0, end: 2, ...original, color: "#C13A48", confidence: .47,
    sourceRegion: { size, bounds, mask: btoa(String.fromCharCode(...bits)) } };
  const run = (candidate = region, native = witness) => mergeRegisteredAssembly([candidate], [native], target, String, 2)[0];
  expect(run()).toMatchObject({ evidence: region.evidence, color: witness.color });
  expect(run({ ...region, evidence: { image: 1, point: [.65, .65] } }).evidence).toEqual(original);
  expect(run({ ...region, evidence: { ...region.evidence, image: 2 } }).evidence).toEqual(original);
  expect(run(region, { ...witness, sourceRegion: { ...witness.sourceRegion, mask: "bad" } }).evidence).toEqual(original);
  expect(run({ ...region, partIds: [2] }).evidence).toEqual(region.evidence);
});

it("uses the registered point for a certified dark whole part even when the model names it correctly", () => {
  const target = { parts: new Map([[1, [0, 1]]]), wholePartIds: new Set([1]) };
  const [region] = parseSemanticAnalysis(result({ ...proposal("Black faceplate", [1]),
    color: "#1A1A1A", evidence: { image: 1, point: [.49, .55] } }), new Set([1]), 2).regions;
  const witness = { start: 0, end: 2, image: 1, point: [.49, .59] as Point, color: "#1C1C1A",
    confidence: .92, sourceRegion: { size: [8, 8] as [number, number], bounds: [0, 0, 8, 8] as [number, number, number, number],
      mask: "//////////8=" } };

  const [merged] = mergeRegisteredAssembly([region], [witness], target, String, 2);
  expect(merged).toMatchObject({
    name: region.name, partIds: [1], color: witness.color, evidence: { image: 1, point: witness.point },
  });
  const wholeLabel = (name: string, kind = region.kind) =>
    mergeRegisteredAssembly([{ ...region, name, kind }], [witness], target, String, 2)[0].name;
  expect(wholeLabel("黑色面罩眼部区域")).toBe("黑色面罩");
  expect(wholeLabel("黑色面罩眼部装饰")).toBe("黑色面罩");
  expect(wholeLabel("黑色面罩眼部装饰", "detail")).toBe("黑色面罩眼部装饰");
  expect(wholeLabel("黑色面罩上的橙色眼状图案")).toBe("黑色面罩");
  expect(wholeLabel("黑色面罩上的橙色眼状图案", "detail")).toBe("黑色面罩上的橙色眼状图案");
  expect(wholeLabel("Black visor eye area")).toBe("Black visor");
  expect(wholeLabel("黑色面罩眼部区域", "detail")).toBe("黑色面罩眼部区域");
  expect(wholeLabel("黑色装饰面板")).toBe("黑色装饰面板");
  const goggles = { ...region, name: "面部黑色护目镜框" };
  const verifyFilledPanel = (candidate = goggles, proof = witness, filled = true) =>
    mergeRegisteredAssembly([candidate], [proof], target, String, 2, [], [], [], filled)[0];
  expect(verifyFilledPanel()).toMatchObject({
    name: "黑色面罩", partIds: [1], evidence: { image: 1, point: witness.point },
  });
  expect(verifyFilledPanel({ ...goggles, name: "Black visor frame" }).name).toBe("Black visor");
  expect(verifyFilledPanel({ ...goggles, name: "黑色安装框" }).name).toBe("黑色安装框");
  expect(verifyFilledPanel(goggles, witness, false).name).toBe(goggles.name);
  expect(verifyFilledPanel(goggles, { ...witness, sourceRegion: undefined }).name).toBe(goggles.name);
  expect(verifyFilledPanel({ ...goggles, kind: "detail" }).name).toBe(goggles.name);
  const decal = { ...region, name: "正面橙色眼睛黑色面罩贴纸" };
  const verifiedLowResolutionLabel = (candidate = decal, filled = true) =>
    mergeRegisteredAssembly([candidate], [], target, String, 2, [], [], [], filled)[0];
  expect(verifiedLowResolutionLabel()).toMatchObject({ name: "黑色面罩", evidence: decal.evidence });
  expect(verifiedLowResolutionLabel(decal, false).name).toBe(decal.name);
  expect(verifiedLowResolutionLabel({ ...decal, color: "#F37216" }).name).toBe(decal.name);
  expect(verifiedLowResolutionLabel({ ...decal, name: "左侧警示贴纸" }).name).toBe("左侧警示贴纸");
});
