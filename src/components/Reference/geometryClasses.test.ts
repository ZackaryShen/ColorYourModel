import { expect, it } from "vitest";
import { adjacentRegions, connectedClass, bindClasses, classifiedSelection, validClasses } from "./geometryClasses";

const rows = ["a", "b", "c", "tire"].map((id, i) => ({
  id, name: id, color: "red", faceIndices: [i * 2, i * 2 + 1], source: i === 0 || i === 3 ? i : null,
}));
const eligible = rows.slice(0, 3);
const byId = new Map([[1, "a"], [2, "b"], [3, "c"]]);
const bind = (...ids: number[][]) => bindClasses({ groups: ids.map(regionIds => ({
  regionIds, name: "front fork", evidence: { image: 1, point: [.4, .5] },
})) }, byId, eligible, [2]);

it("joins only supported surfaces and remaps photo evidence after mirror filtering", () => {
  const classes = bind([1, 2]);
  expect(classes[0].evidence.image).toBe(3);
  const { selected, chosen } = classifiedSelection(rows, classes, false, new Map());
  expect([...chosen]).toEqual(["a","b","tire"]);
  expect(selected.map(r => [r.name, r.faceIndices])).toEqual([["front fork",[0,1,2,3]],["tire",[6,7]]]);
  expect(classifiedSelection(rows, [], false, new Map()).selected).toEqual([rows[0],rows[3]]);
  expect(rows[0].faceIndices).toEqual([0,1]);
});
it("preserves rejected children and keeps the remaining unnamed groups independent", () => {
  const s = classifiedSelection(rows, bind([1,2]), true, new Map([["a", false]]));
  expect(s.selected.map(g => g.faceIndices)).toEqual([[2,3],[4,5],[6,7]]);
});
it("drops ambiguous merges, unknown IDs and edits that reuse IDs with different faces", () => {
  expect(bind([1,2],[1],[3],[4],[1,1]).map(c=>c.numbers)).toEqual([[3]]);
  expect(validClasses(bind([1,2],[3]), [{...rows[0],faceIndices:[0,8]},...eligible.slice(1)])
    .map(c=>c.numbers)).toEqual([[3]]);
});
it("keeps manual choices when AI adds a label or is switched off", () => {
  const overrides = new Map([["a",false],["b",true]]);
  for (const groups of [bind([1,2]), []]) {
    expect([...classifiedSelection(rows, groups, false, overrides).chosen]).toEqual(["b","tire"]);
  }
});

it("requires a shared edge through selected members, never an unselected bridge or point contact", () => {
  const triangles = new Uint32Array([0,1,2, 2,1,3, 2,3,4]);
  const parts = eligible.map((g,i) => ({...g,faceIndices:[i]}));
  const edges = adjacentRegions(byId, parts, triangles, 5);
  expect(edges).toEqual([[1,2],[2,3]]);
  expect(connectedClass([1,3], edges)).toBe(false);
  expect(connectedClass([3,1,2], edges)).toBe(true);
  expect(connectedClass([1], [])).toBe(true);
});

it("can undo just one merge and never joins across a deselected bridge", () => {
  const groups = bind([1,2,3]);
  const split = classifiedSelection(rows, groups, false, new Map(), new Set(groups));
  expect(split.selected).toEqual(rows);
  const partial = classifiedSelection(rows, groups, false, new Map([["b",false]]));
  expect(partial.selected).toEqual([rows[0],rows[2],rows[3]]);
});
