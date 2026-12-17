// @vitest-environment node
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createOpenSCAD } from "openscad-wasm";
import { expect, it } from "vitest";
import { editRunningGear } from "./motorcycleEdit";
import type { BandMesh } from "./band";

async function render(source: string) {
  const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
  return scad.renderToStl(source);
}

function tube(radius: number, length: number, count = 32): BandMesh {
  const vertices = [], faces = [];
  for (const z of [0, length]) for (const r of [radius, radius / 3]) {
    for (let i = 0; i < count; i++) {
      const a = 2 * Math.PI * i / count;
      vertices.push(r * Math.cos(a), r * Math.sin(a), z);
    }
  }
  for (const [a,b] of [[0,2],[2,3],[3,1],[1,0]]) for (let i = 0; i < count; i++) {
    const j = (i+1)%count;
    faces.push(a*count+i,a*count+j,b*count+i,b*count+i,a*count+j,b*count+j);
  }
  return {vertices: new Float32Array(vertices), faces: new Uint32Array(faces),
    segmentLabels: new Uint32Array(faces.length/3)};
}

function edit(mesh: BandMesh, mode: "wheel" | "axle", delta: number, hidden = new Set<number>()) {
  return editRunningGear(mesh, {mode, delta, firstFace:0, endFace:mesh.faces.length/3}, hidden, render);
}

it("changes outer diameter without resizing the hub or the source", async () => {
  const mesh = tube(20,10);
  const out = await edit(mesh,"wheel",1);
  expect(out.vertices[0]).toBeCloseTo(20.5);
  expect(out.vertices[3*32]).toBe(mesh.vertices[3*32]);
  expect(mesh.vertices[0]).toBe(20);
  expect(out.faceIndices.length).toBeLessThan(mesh.faces.length/3);
});
it("changes pin length while keeping a vertical pin on the bed", async () => {
  const out = await edit(tube(2,25),"axle",-.8);
  expect(out.vertices[2]).toBe(0);
  expect(out.vertices[3*64+2]).toBeCloseTo(24.2);
});
it("rejects hidden parts, square blanks, wrong axes and large deltas", async () => {
  await expect(edit(tube(20,10),"wheel",1,new Set([0]))).rejects.toThrow(/hidden/);
  await expect(edit(tube(20,10,4),"wheel",1)).rejects.toThrow();
  await expect(edit(tube(20,10),"axle",1)).rejects.toThrow();
  await expect(edit(tube(2,25),"axle",3)).rejects.toThrow();
});

const fixture = process.env.CYM_GEAR_FIXTURE, folder = process.env.CYM_GEAR_EVIDENCE;
it.runIf(fixture && folder)("measures four independent changes on the original plate", async () => {
  const {plate, authoredAssembly} = JSON.parse(readFileSync(fixture!, "utf8"));
  const mesh = {vertices: new Float32Array(plate.vertices), faces: new Uint32Array(plate.faces),
    segmentLabels: new Uint32Array(plate.faceCount)};
  const cases = JSON.parse(readFileSync(join(folder!,"cases.json"),"utf8"));
  expect(cases).toHaveLength(4);
  for (const {mode, delta, face, name} of cases) {
    const range = authoredAssembly.find((r: {firstFace:number;endFace:number}) => face >= r.firstFace && face < r.endFace);
    const {moves,faceIndices} = await editRunningGear(mesh,{mode,delta,...range},new Set(),render);
    expect(moves.length).toBeGreaterThan(0);
    writeFileSync(join(folder!,name+".json"),JSON.stringify({moves,region:{name,faceIndices}}));
  }
},30000);

it("rejects shared vertices and an expanded wheel touching another part", async () => {
  const part = tube(20,10);
  const n = part.vertices.length/3;
  const range = {mode:"wheel", firstFace:0, endFace:part.faces.length/3, delta:1} as const;
  for (const shared of [true,false]) {
    const mesh = {
      ...part,
      vertices:new Float32Array([...part.vertices, 20.2,0,1, 21,0,1, 21,1,1]),
      faces:new Uint32Array([...part.faces,shared ? 0 : n,n+1,n+2]),
    };
    await expect(editRunningGear(mesh,range,new Set(),render)).rejects.toThrow(shared ? /shares/ : /clearance/);
  }
});
