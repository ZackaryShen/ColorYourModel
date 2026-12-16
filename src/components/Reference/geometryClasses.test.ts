import { expect, it } from "vitest";
import { adjacentRegions, connectedClass, bindClasses, reviewViews, pairClasses, classifiedSelection, validClasses } from "./geometryClasses";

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

const photos = [{ id: 10, url: "side", view: "side" }, { id: 11, url: "back", view: "back" },
  { id: 12, url: "a", view: "oblique" }];
const observed = (name = "Fork", image = 2) => bindClasses({ groups: [{
  name: "fork", regionIds: [1], evidence: { image: 1, point: [.2,.5] },
  other: { name, image, point: [.7,.3] },
}] }, byId, eligible, [2,0]);

it("checks each point in its own original photo after reordering", () => {
  const seen: number[] = [];
  const { names } = reviewViews(observed(), photos, c => !!seen.push(c.evidence.image));
  expect(seen).toEqual([3,1]);
  expect(names[0].other).toEqual({ image:1, name:"Fork", point:[.7,.3] });
  expect(reviewViews(observed(), photos, c => c.evidence.image === 1).names).toEqual([]);
  expect(reviewViews(observed(), photos, c => c.evidence.image === 3).names[0].other).toBeUndefined();
});

it("keeps conflicting names out of the selection and merges", () => {
  const { names, conflicts } = reviewViews(observed("hub"), photos, () => true);
  expect(conflicts.map(c => c.other?.name)).toEqual(["hub"]);
  expect(names).toEqual([]);
  expect(classifiedSelection(rows, names, false, new Map()).selected).toEqual([rows[0],rows[3]]);
});

it("does not count duplicate photos, unknown views or missing evidence as agreement", () => {
  for (const change of [{ url: "a" }, { view: "unknown" }, { view: "oblique" }]) {
    const refs = [{...photos[0], ...change}, ...photos.slice(1)];
    expect(reviewViews(observed(), refs, () => true).names).toEqual(bind([1]).map(c=>({...c,
      name:"fork", evidence:{image:3,point:[.2,.5]}})));
  }
  for (const i of [0,1,3,1.2]) expect(observed("fork",i)[0].other).toBeUndefined();
  expect(reviewViews(bind([1]), photos, () => true).names).toEqual(bind([1]));
});

it("carries each member's own second view through a pair and subsequent split", () => {
  const [a] = observed();
  const b = {...a, members:[rows[1]], numbers:[2], other:{...a.other!,image:2}};
  const [left,right] = [a,b].map(c=>({...c, members:c.members.map(m=>({...m,id:"geometry:0:8:"+m.id}))}));
  const pair = pairClasses([left,right],[[1,2]],[[1,2]],()=>false);
  expect(pair[0].partnerOther).toEqual(b.other);
  expect(validClasses(pair, right.members)).toEqual([right]);
});

it("compares the same faces across renumbered maps and remaps the previous photo", () => {
  const history = new Map();
  const [first] = bind([1]);
  reviewViews([first], photos, () => true, history);
  const next = {...first, numbers:[7], members:[{...rows[0], id:"new", faceIndices:[1,0]}],
    evidence:{...first.evidence, image:1}};
  const reordered = [photos[0],photos[2],photos[1]];
  const agree = reviewViews([next], reordered, () => true, history);
  expect(agree.names[0].other).toMatchObject({image:2, previous:true});
  const dispute = reviewViews([{...next,name:"hub"}], reordered, () => true, history);
  expect(dispute.names).toEqual([]);
  expect(dispute.conflicts[0].other?.name).toBe("front fork");
  const changed = {...next, members:[{...rows[0],faceIndices:[0,4]}]};
  expect(reviewViews([changed], reordered, () => true, history).names[0].other).toBeUndefined();
  expect(reviewViews([next], reordered, () => true, history, [0,2]).names[0].other).toBeUndefined();
  expect(history.has(photos[2].id)).toBe(false);
});

it("never credits an unregistered view as current or historical support", () => {
  for (const unregistered of [1,3]) {
    const history = new Map();
    const result = reviewViews(observed(), photos,
      c => c.evidence.image === unregistered ? "unverified" : true, history);
    expect(result.names).toHaveLength(1);
    expect(result.names[0].other).toBeUndefined();
    expect(history.has(photos[unregistered-1].id)).toBe(false);
  }
});

it("keeps fitted anchors on the guide without relabelling them or merging them into nearby panels", () => {
  const fitted = { ...rows[1], fitted: true, name: "Saddle" };
  const groups = bindClasses({ groups: [[1],[2]].map(regionIds => ({
    regionIds, name: "Tank", evidence: { image: 1, point: [.4, .5] },
  })) }, byId, [rows[0],fitted], [0]);
  expect(groups.map(g => g.numbers)).toEqual([[1]]);
  const { selected } = classifiedSelection([rows[0],fitted], groups, false, new Map());
  expect(selected.map(g => g.name)).toEqual(["Tank","Saddle"]);
});
