import { expect, it } from "vitest";
import { adjacentRegions, connectedClass, bindClasses, pairClasses, classifiedSelection, validClasses } from "./geometryClasses";

const rows = ["a", "b", "c", "tire"].map((id, i) => ({
  id, name: id, color: "red", faceIndices: [i * 2, i * 2 + 1], source: i === 0 || i === 3 ? i : null,
}));
const eligible = rows.slice(0, 3);
const byId = new Map([[1, "a"], [2, "b"], [3, "c"]]);
const bind = (...ids: number[][]) => bindClasses({ groups: ids.map(regionIds => ({
  regionIds, name: "front fork", evidence: { image: 1, point: [.4, .5] },
})) }, byId, eligible, [2]);

it("keeps names independent and remaps photo evidence after mirror filtering", () => {
  const classes = bind([1], [2]);
  expect(classes[0].evidence.image).toBe(3);
  const { selected, chosen } = classifiedSelection(rows, classes, false, new Map());
  expect([...chosen]).toEqual(["a","b","tire"]);
  expect(selected.map(r => [r.name, r.faceIndices])).toEqual([["front fork",[0,1]],["front fork",[2,3]],["tire",[6,7]]]);
  expect(classifiedSelection(rows, [], false, new Map()).selected).toEqual([rows[0],rows[3]]);
  expect(rows[0].faceIndices).toEqual([0,1]);
});
it("preserves rejected children and keeps the remaining unnamed groups independent", () => {
  const s = classifiedSelection(rows, bind([1],[2]), true, new Map([["a", false]]));
  expect(s.selected.map(g => g.faceIndices)).toEqual([[2,3],[4,5],[6,7]]);
});
it("drops ambiguous merges, unknown IDs and edits that reuse IDs with different faces", () => {
  expect(bind([1],[1],[3],[4],[1,1]).map(c=>c.numbers)).toEqual([[3]]);
  expect(validClasses(bind([1],[3]), [{...rows[0],faceIndices:[0,8]},...eligible.slice(1)])
    .map(c=>c.numbers)).toEqual([[3]]);
});
it("keeps manual choices when AI adds a label or is switched off", () => {
  const overrides = new Map([["a",false],["b",true]]);
  for (const groups of [bind([1],[2]), []]) {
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

const parts = eligible.map((g, i) => ({ ...g, id: "geometry:0:10:" + i + ":pending" }));
const singles = parts.map((m,i) => ({...bind([i+1])[0], members:[m]}));

it("never uses one evidence point for the old motorcycle unions", () => {
  const ids = [[5,9], [6,14], [1,5,15], [3,10], [12,13]];
  const all = Array.from({length:15}, (_,i) => ({ ...rows[0], id: String(i+1) }));
  const mapping = new Map(all.map((m,i) => [i+1,m.id]));
  expect(bindClasses({groups:ids.map(regionIds => ({
    regionIds, name:"panel", evidence:{ image:1,point:[.5,.5] },
  }))},mapping,all,[0])).toEqual([]);
});

it("keeps both names and face sets on undo, and restores the remaining name after deselection", () => {
  const groups = pairClasses(singles.slice(0,2), [[1,2]], [[1,2]], () => true);
  const approved = new Set(groups);
  expect(groups[0].autoMerge).toBe(true);
  const result = classifiedSelection(parts, groups, false, new Map(), approved);
  expect(result.selected.map(g => [g.name, g.faceIndices])).toEqual([["front fork",[0,1,2,3]]]);
  const split = classifiedSelection(parts, groups, false, new Map());
  expect(split.chosen).toEqual(result.chosen);
  expect(split.selected.map(g => g.name)).toEqual(["front fork #1","front fork #2"]);
  const partial = classifiedSelection(parts, groups, false, new Map([[parts[0].id,false]]), approved);
  expect(partial.selected.map(g => [g.name,g.faceIndices])).toEqual([["front fork #2",[2,3]]]);
});

it("rejects conflicting, nonadjacent, cross-object and differently named pairs without losing names", () => {
  const edges: [number,number][] = [[1,2],[2,3]];
  for (const pairs of [[[1,2],[2,3]],[[1,3]],[[1,9]],[]] as [number,number][][]) {
    expect(pairClasses(singles,pairs,edges,()=>true)).toEqual(singles);
  }
  for (const other of [{ ...singles[1], name:"wheel" },{ ...singles[1], members:[{...parts[1],id:"geometry:10:20:1:pending"}] }]) {
    const names=[singles[0],other];
    expect(pairClasses(names,[[1,2]],edges,()=>true)).toEqual(names);
  }
  const weak=pairClasses(singles,[[1,2]],edges,()=>false);
  expect(weak[0].autoMerge).toBe(false);
  expect(classifiedSelection(parts,weak,false,new Map()).selected).toHaveLength(3);
});

it("editing one partner invalidates the union without deleting the other name", () => {
  const pair = pairClasses(singles.slice(0,2), [[1,2]], [[1,2]], () => true);
  const retained = validClasses(pair, [{...parts[0],faceIndices:[77]},parts[1]]);
  expect(retained).toEqual([singles[1]]);
});
