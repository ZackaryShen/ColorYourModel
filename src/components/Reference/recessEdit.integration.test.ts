// @vitest-environment node
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { Ray, Vector3 } from "three";
import { createOpenSCAD } from "openscad-wasm";
import { describe, expect, it } from "vitest";
import type { BandMesh, Point } from "./band";
import { editRecess, type RecessPick } from "./recessEdit";

interface Fixture {
  mesh: BandMesh;
  picks: RecessPick[];
  labelledWallFaces: number[];
  datum: {
    widthRay: { at: Point; left: Point };
    depthRay: { at: Point; back: Point; front: Point };
    outsideReference: { datum: Point; widthAxis: Point; depthAxis: Point; widthHalfSpan: number; depthMin: number; depthMax: number };
  };
}

function fixture(): Fixture {
  const path = process.env.CYM_RECESS_FIXTURE;
  if (path) {
    const { vertices, faces, picks, datum, labelledWallFaces } = JSON.parse(readFileSync(path, "utf8"));
    return { mesh: { vertices: vertices.flat(), faces: faces.flat(), segmentLabels: new Uint32Array(faces.length) }, picks, datum, labelledWallFaces };
  }

  const vertices: number[] = [];
  const faces: number[] = [];
  const verticesByPosition = new Map<string, number>();
  const vertex = (point: Point) => {
    const key = point.join(",");
    const id = verticesByPosition.get(key);
    if (id !== undefined) return id;
    const next = vertices.length / 3;
    vertices.push(...point);
    verticesByPosition.set(key, next);
    return next;
  };
  const patch = (rows: number[], columns: number[], point: (u: number, v: number) => Point) => {
    for (let i = 1; i < rows.length; i++) for (let j = 1; j < columns.length; j++) {
      const a = vertex(point(rows[i - 1], columns[j - 1]));
      const b = vertex(point(rows[i], columns[j - 1]));
      const c = vertex(point(rows[i], columns[j]));
      const d = vertex(point(rows[i - 1], columns[j]));
      faces.push(a, b, d, b, c, d);
    }
  };
  const vertical = [-5, 0, 5];
  const across = [-10, -5, 0, 5, 10];
  const along = [0, 5, 10, 15, 20, 25, 30];
  patch(along, vertical, (y, z) => [-10, y, z]);
  const right = faces.length / 3;
  patch(along, [...vertical].reverse(), (y, z) => [10, y, z]);
  const rear = faces.length / 3;
  patch(across, [...vertical].reverse(), (x, z) => [x, 0, z]);
  const labelledWallFaces = Array.from({ length: faces.length / 3 }, (_, i) => i);
  const floor = faces.length / 3;
  patch(across, along, (x, y) => [x, y, -5]);
  patch([10, 15, 25, 35], along, (x, y) => [x, y, 5]);
  const facePick = (face: number): RecessPick => ({
    face,
    position: [0, 1, 2].map(axis => (vertices[3 * faces[3 * face] + axis] +
      vertices[3 * faces[3 * face + 1] + axis] +
      vertices[3 * faces[3 * face + 2] + axis]) / 3) as Point,
  });
  const front = { face: floor + 22, position: [0, 30, -5] as Point };
  return {
    mesh: { vertices, faces, segmentLabels: new Uint32Array(faces.length / 3) },
    picks: [facePick(8), facePick(right + 10), facePick(rear + 8), front],
    labelledWallFaces,
    datum: {
      widthRay: { at: [0, 8, 0], left: [-1, 0, 0] },
      depthRay: { at: [0, 8, 0], back: [0, -1, 0], front: front.position },
      outsideReference: { datum: [0, 0, 0], widthAxis: [-1, 0, 0], depthAxis: [0, -1, 0], widthHalfSpan: 30, depthMin: -30, depthMax: 9 },
    },
  };
}

function dimensions(mesh: BandMesh, datum: Fixture["datum"]) {
  function hit(origin: Point, axis: Vector3) {
    const ray = new Ray(new Vector3(...origin), axis.normalize());
    const p = new Vector3(), a = new Vector3(), b = new Vector3(), c = new Vector3();
    let distance = Infinity;
    for (let i = 0; i < mesh.faces.length; i += 3) {
      a.fromArray(mesh.vertices, 3 * mesh.faces[i]);
      b.fromArray(mesh.vertices, 3 * mesh.faces[i + 1]);
      c.fromArray(mesh.vertices, 3 * mesh.faces[i + 2]);
      if (ray.intersectTriangle(a, b, c, false, p)) {
        distance = Math.min(distance, p.distanceTo(ray.origin));
      }
    }
    return distance;
  }

  const { widthRay, depthRay } = datum;
  const left = new Vector3(...widthRay.left);
  const back = new Vector3(...depthRay.back).normalize();
  const fromFront = new Vector3(...depthRay.at).sub(new Vector3(...depthRay.front)).dot(back);
  return [
    hit(widthRay.at, left) + hit(widthRay.at, left.clone().negate()),
    fromFront + hit(depthRay.at, back),
  ];
}

describe("OpenSCAD recessed slot", () => {
  it.each([
    { field: "width", widthDelta: 2, depthDelta: 0, axis: 0 },
    { field: "depth", widthDelta: 0, depthDelta: 1.5, axis: 1 },
  ])("updates $field on the original slot surfaces", async ({ field, widthDelta, depthDelta, axis }) => {
    const { mesh, picks, labelledWallFaces, datum } = fixture();
    const scad = await createOpenSCAD({ print: () => {}, printErr: () => {} });
    const result = await editRecess(mesh, picks, { widthDelta, depthDelta }, new Set(), scad.renderToStl);
    const before = dimensions(mesh, datum);
    const after = dimensions({ ...mesh, vertices: result.vertices }, datum);
    const requested = [widthDelta, depthDelta];
    for (let i = 0; i < 2; i++) {
      expect(Math.abs(after[i] - before[i] - requested[i])).toBeLessThan(0.2);
    }
    const expectedFaces = new Set(labelledWallFaces);
    const selected = new Set(result.faceIndices);
    const a = new Vector3(), b = new Vector3(), c = new Vector3();
    let intersection = 0, union = 0;
    for (const face of new Set([...expectedFaces, ...selected])) {
      a.fromArray(result.vertices, 3 * mesh.faces[face * 3]);
      b.fromArray(result.vertices, 3 * mesh.faces[face * 3 + 1]);
      c.fromArray(result.vertices, 3 * mesh.faces[face * 3 + 2]);
      const area = b.sub(a).cross(c.sub(a)).length() / 2;
      if (expectedFaces.has(face) && selected.has(face)) intersection += area;
      union += area;
    }
    const outside = datum.outsideReference;
    const origin = new Vector3(...outside.datum);
    const x = new Vector3(...outside.widthAxis);
    const y = new Vector3(...outside.depthAxis);
    const moved = new Set(result.moves.map(({ vertex }) => vertex));
    for (let i = 0; i < mesh.vertices.length / 3; i++) {
      a.fromArray(mesh.vertices, 3 * i).sub(origin);
      if (Math.abs(a.dot(x)) > outside.widthHalfSpan || a.dot(y) < outside.depthMin || a.dot(y) > outside.depthMax) {
        expect(moved.has(i)).toBe(false);
      }
    }
    const originalNormal = new Vector3();
    for (let i = 0; i < mesh.faces.length; i += 3) {
      const indices = [mesh.faces[i], mesh.faces[i + 1], mesh.faces[i + 2]];
      if (!indices.some((vertex) => moved.has(vertex))) continue;
      a.fromArray(mesh.vertices, 3 * indices[0]);
      b.fromArray(mesh.vertices, 3 * indices[1]);
      c.fromArray(mesh.vertices, 3 * indices[2]);
      originalNormal.copy(b.sub(a).cross(c.sub(a)));
      a.fromArray(result.vertices, 3 * indices[0]);
      b.fromArray(result.vertices, 3 * indices[1]);
      c.fromArray(result.vertices, 3 * indices[2]);
      expect(originalNormal.dot(b.sub(a).cross(c.sub(a)))).toBeGreaterThan(1e-4 * originalNormal.lengthSq());
    }
    const output = process.env.CYM_RECESS_EVIDENCE;
    if (output) {
      writeFileSync(join(output, field + ".json"), JSON.stringify({
        moves: result.moves,
        region: { name: "开口槽内壁", faceIndices: result.faceIndices },
        measurements: { original: before, edited: after, requested, targetAxis: axis },
        areaIoU: intersection / union,
        outsideUnchanged: true,
      }));
    }
    expect(intersection / union).toBeGreaterThanOrEqual(0.80);
  }, 20_000);

  it("rejects three picks that do not lie on opposing walls and a back wall", async () => {
    const { mesh, picks } = fixture();
    const render = async () => { throw Error("Unexpected OpenSCAD call"); };
    picks[1] = picks[0];
    await expect(editRecess(mesh, picks, { widthDelta: 2, depthDelta: 0 }, new Set(), render))
      .rejects.toThrow(/opposing|distinct/i);
  });

  it("rejects a hidden wall before editing", async () => {
    const { mesh, picks } = fixture();
    mesh.segmentLabels[picks[2].face] = 3;
    const render = async () => { throw Error("Unexpected OpenSCAD call"); };
    await expect(editRecess(mesh, picks, { widthDelta: 0, depthDelta: 1 }, new Set([3]), render))
      .rejects.toThrow(/hidden/i);
  });
});
