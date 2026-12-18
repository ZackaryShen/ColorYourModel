// @vitest-environment node
import { expect, it } from "vitest";
import { createOpenSCAD } from "openscad-wasm";
import { readNames, reconcile, splitTargets } from "./whiteReview";
import { splitWhiteMesh } from "./whiteSplit";

const numbers = new Map([["a",1], ["b",2], ["c",3]]);
const read = (parts: unknown[], split: number[] = []) => readNames({parts,split}, [[1,2],[1]], numbers);

it("rejects hidden, invented, disputed and split IDs and counts repeats once", () => {
  expect(() => readNames(null, [], numbers)).toThrow();
  const pass = read([[1,"hand"],[1,"foot"],[2,"seat"],[3,"back"],[4,"face"]], [2,3]);
  expect([...pass.names]).toEqual([]);
  expect([...pass.split]).toEqual(["b"]);
  expect(read([[1,"x".repeat(65)],[2,"\n"]]).names.size).toBe(0);
  const only = read([[1,"eye"],[1,"eye"]]);
  expect(reconcile(numbers,[only]).get("a")?.suggested).toBeUndefined();
});

it("allows two agreeing observations but preserves qualifiers and vetoes a split", () => {
  const a = read([[1,"油箱"],[2,"左手"]]);
  const b = read([[1,"坐垫"],[2,"右手"]]);
  const c = read([[1,"座椅"]]);
  const result = reconcile(numbers,[a,b,c]);
  expect(result.get("a")).toEqual({number:1, choices:["坐垫","油箱"], suggested:"坐垫"});
  expect(result.get("b")?.suggested).toBeUndefined();
  expect(reconcile(numbers,[read([],[1]),b,c]).get("a")?.suggested).toBeUndefined();
});

it("reserves space for both children and caps worker jobs", () => {
  const groups = ["a","b"].map(id => ({id,name:id,faceIndices:[0],source:null}));
  const first = read([[1,"head"]],[2]);
  const full = new Map(Array.from({length:48},(_,i) => [String(i),i+1] as const));
  expect(splitTargets(groups, first, full)).toHaveLength(0);
  expect(splitTargets(groups, first, numbers).map(g=>g.id)).toEqual(["b","a"]);
});

it("checks a real OpenSCAD split for lossless face ownership and rejects a uniform tube", async () => {
  const run = (neck: number) => {
    const vertices: number[] = [], faces: number[] = [];
    const n = 12;
    for (const [i,z] of [-6,-3,-.5,.5,3,6].entries()) {
      const r = Math.abs(z)<1 ? neck : 2;
      for (let j=0; j<n; j++) {
        const angle = j*2*Math.PI/n;
        vertices.push(r*Math.cos(angle),r*Math.sin(angle),z);
        if (i) {
          const a = i*n+j, b = i*n+(j+1)%n;
          faces.push(a-n,b-n,a, a,b-n,b);
        }
      }
    }
    const group = {id:"a",name:"region",faceIndices:Array.from({length:faces.length/3},(_,i)=>i),source:null};
    return splitWhiteMesh({mode:"white-split", mesh:{vertices,faces}, groups:[group],requested:[]},
      async source => (await createOpenSCAD({print(){},printErr(){}})).renderToStl(source));
  };
  expect(await run(2)).toEqual([]);
  const [cut] = await run(.5);
  expect(cut.children).toHaveLength(2);
  expect(cut.children.every(g=>g.faceIndices.length)).toBe(true);
  expect(cut.children.flatMap(g=>g.faceIndices).sort((a,b)=>a-b)).toEqual(Array.from({length:120},(_,i)=>i));
});
