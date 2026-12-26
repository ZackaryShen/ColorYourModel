import { expect, it } from "vitest";
import { BufferAttribute, BufferGeometry, Vector3 } from "three";
import type { MeshData } from "../../types/mesh";
import { brushBuffers, faceCapacity, originalFace, patchGeometry, pickedChild, uploadFaces } from "./brushBuffers";

it("keeps the original picking tree valid across nested splits and inherits visibility", () => {
  const geometry = new BufferGeometry();
  const original: MeshData = {
    vertices: [0,0,0, 1,0,0, 0,1,0], faces: [0,1,2], faceCount: 1,
    faceColors: [255,255,255,255], segmentLabels: [7], segments: [],
    bbox: {min: [0,0,0], max: [1,1,0]},
  };
  for (const key of ["position", "normal", "color", "aSegLabel", "aHidden"]) {
    const width = key.startsWith("a") ? 1 : 3;
    geometry.setAttribute(key, key === "color" ? new BufferAttribute(new Uint8Array(27), 3, true) : new BufferAttribute(new Float32Array(width*9), width));
  }
  geometry.getAttribute("position").array.set(original.vertices);
  geometry.getAttribute("normal").array.set([0,0,1, 0,0,1, 0,0,1]);
  geometry.getAttribute("aHidden").array.fill(-1,0,3);
  geometry.userData.pickSnapshot = true;
  brushBuffers.set(original.faces, {base: new BufferGeometry(), geometry, colors: original.faceColors});
  const first = {...original, vertices: [...original.vertices,.5,0,0], faces: [0,3,2, 3,1,2],
    faceCount: 2, faceColors: [...original.faceColors,255,0,0,255], segmentLabels: [7,7]};
  patchGeometry(original, first, [0], new Uint32Array([1]));
  expect(originalFace(geometry, 1)).toBe(0);
  expect(originalFace(geometry, 2)).toBe(2);
  const point = new Vector3(.85,.05,0);
  expect(pickedChild(geometry,0,point)).toBe(1);
  const second = {...first, vertices: [...first.vertices,.75,0,0], faces: [0,3,2, 3,4,2, 4,1,2],
    faceCount: 3, faceColors: [...first.faceColors,0,255,0,255], segmentLabels: [7,7,7]};
  patchGeometry(first, second, [1], new Uint32Array([2]));
  expect(originalFace(geometry, 2)).toBe(0);
  expect(originalFace(geometry, 3)).toBe(3);
  expect(pickedChild(geometry,0,point)).toBe(2);
  expect(pickedChild(geometry,0,new Vector3(.6,.05,0))).toBe(1);
  expect(pickedChild(geometry,0,new Vector3(.2,.05,0))).toBe(0);
  expect(geometry.drawRange.count).toBe(9);
  expect(geometry.getAttribute("aHidden").getX(8)).toBe(-1);
  expect(geometry.getAttribute("aSegLabel").getX(8)).toBe(7);
  expect(geometry.getAttribute("color").getY(8)).toBe(1);
  expect(geometry.getAttribute("normal").getZ(8)).toBe(1);
});

it("keeps the measured fine stroke inside a bounded reserve on large models", () => {
  const faces = 1_879_325;
  expect(faceCapacity(faces)).toBeGreaterThanOrEqual(faces + 98_412);
  expect(faceCapacity(1600)).toBe(1700);
  expect(faceCapacity(8_000_000) - 8_000_000).toBeLessThanOrEqual(131_072);
});

it("uploads separated dirty pages without overwriting queued changes or exceeding capacity", () => {
  const attr = new BufferAttribute(new Float32Array(4099 * 9), 3);
  uploadFaces(attr, [4098, 1, 1024, 1025], 9);
  uploadFaces(attr, [2050], 9);
  expect(attr.updateRanges).toEqual([
    {start: 0, count: 2048*9}, {start: 4096*9, count: 27}, {start: 2048*9, count: 1024*9},
  ]);
});

it("reuses the split workspace without overwriting a picking snapshot", async () => {
  const { extendSurface } = await import("./brushBuffers");
  const base = new BufferGeometry(), geometry = new BufferGeometry();
  const source = {
    vertices: new Float32Array(3*150), faces: new Uint32Array(3*290),
    segmentLabels: new Uint32Array(290), faceColors: new Uint8Array(4*290), faceCount: 290,
  } as MeshData;
  source.faces[0] = 10;
  base.setIndex(new BufferAttribute(source.faces as Uint32Array, 1));
  const a = extendSurface(source, 291, 151);
  geometry.userData.pickSnapshot = true;
  brushBuffers.set(a.faces, { base, geometry, colors: a.faceColors });
  const b = extendSurface({ ...source, ...a, faceCount: 291 }, 292, 152);
  expect(b.faces.buffer).toBe(a.faces.buffer);
  expect(b.segmentLabels.buffer).toBe(a.segmentLabels.buffer);
  expect(b.faceColors.buffer).toBe(a.faceColors.buffer);
  expect(b.vertices.buffer).toBe(a.vertices.buffer);
  expect(b.faces.length).toBe(292*3);
  b.faces[0] = 22;
  expect(source.faces[0]).toBe(10);
  base.setIndex(new BufferAttribute(b.faces, 1));
  brushBuffers.set(b.faces, { base, geometry, colors: b.faceColors });
  const c = extendSurface({ ...source, ...b, faceCount: 292 }, 293, 153);
  c.faces[0] = 42;
  expect(base.index!.array[0]).toBe(22);
});

it("keeps a pending whole-model upload when another undo dirties only one page", async () => {
  const { uploadAll } = await import("./brushBuffers");
  const attr = new BufferAttribute(new Uint8Array(4096*9), 3, true);
  attr.needsUpdate = true;
  uploadAll(attr);
  uploadFaces(attr,[4095],9);
  expect(attr.updateRanges).toEqual([{start:0,count:4096*9}]);
  attr.clearUpdateRanges();
  uploadFaces(attr,[4095],9);
  expect(attr.updateRanges).toEqual([{start:3072*9,count:1024*9}]);
});

it("bumps the version after Three's initial upload retained a full range", () => {
  const attr = new BufferAttribute(new Uint8Array(8*9), 3, true);
  uploadFaces(attr, [0], 9);
  const createdAt = attr.version; // WebGLAttributes.createBuffer does not clear ranges.
  expect(attr.updateRanges).toEqual([{start:0, count:72}]);
  attr.array[0] = 42;
  uploadFaces(attr, [0], 9);
  expect(attr.version).toBeGreaterThan(createdAt);
  expect(attr.updateRanges).toHaveLength(1);
});
