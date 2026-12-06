import { describe, expect, test } from "vitest";
import { bindBracketChoice, bracketSourceFor, prepareBracketReliefs, type BracketReliefProof } from "./semanticReliefBracket";

const raster = {
  width: 12, height: 10,
  firstHit: Int32Array.from({ length: 120 }, (_, i) => {
    const x = i % 12, y = Math.floor(i / 12);
    return y >= 3 && y <= 5 && x >= 3 && x <= 8 ? (x < 6 ? 0 : 1) : -1;
  }),
};
const proof: BracketReliefProof = {
  faces: [0, 1, 2],
  sources: [{
    image: 2,
    point: [.45, .44],
    size: [10, 10],
    bounds: [3, 4, 4, 1],
    compatibleMask: "Dw==",
  }],
};

describe("bind a compound relief to its current assembly lock", () => {
  test("keeps only currently visible original faces on the same editable part", () => {
    const [part] = prepareBracketReliefs([proof], raster, new Map([[11, [0, 1, 2]]]), 30);
    expect(part.partId).toBe(11);
    expect(part.proposal.id).toBe(30);
    expect(part.proposal.faceIndices).toEqual([0, 1]);
    expect(part.proposal.pixels).toBe(18);
    expect(part.proposal.bbox).toEqual([.25, .3, .75, .6]);
    expect(prepareBracketReliefs([proof], raster, new Map([[11, [0, 1]], [12, [2]]]), 30)).toEqual([]);
  });

  test("binds using the measured point after both points agree with that same upload", () => {
    const [part] = prepareBracketReliefs([proof], raster, new Map([[11, [0, 1, 2]]]), 30);
    expect(bracketSourceFor(part, 1, [.35, .45])).toBeNull();
    expect(bracketSourceFor(part, 2, [.35, .75])).toBeNull();
    const source = bracketSourceFor(part, 2, [.35, .45])!;
    expect(bindBracketChoice(source, [.35, .45], [.66, .45])).toEqual([.45, .44]);
    expect(bindBracketChoice(source, [.35, .75], [.66, .45])).toBeNull();
    expect(bindBracketChoice(source, [.35, .45], [.66, .75])).toBeNull();
  });
});

test("a complete surface comparison keeps broad distinct competitors and excludes tiny in-band fragments", async () => {
  const { comparableBracketOptions } = await import("./semanticReliefBracket");
  const complete = {
    id: 10, bbox: [.2, .2, .8, .4], pixels: 60, faceIndices: [0, 1, 2],
    point: [.5, .3], angles: [], polygon: [],
  } as const;
  const proposal = (id: number, faces: number[], box: [number, number, number, number]) => ({
    ...complete, id, bbox: box, faceIndices: faces, point: [.5, .3] as [number, number],
    angles: [], polygon: [],
  });
  const full = proposal(10, [0, 1, 2], [.2, .2, .8, .4]);
  const tiny = proposal(11, [0], [.2, .2, .55, .4]);
  const independent = proposal(12, [3, 4], [.2, .45, .8, .65]);
  const substantial = proposal(13, [1, 2], [.35, .2, .8, .4]);
  const samples = new Map([[0, 9], [1, 26], [2, 25], [3, 25], [4, 24]]);
  expect(comparableBracketOptions(full, [tiny, independent, substantial], samples).map(x => x.id))
    .toEqual([13, 12]);
});
