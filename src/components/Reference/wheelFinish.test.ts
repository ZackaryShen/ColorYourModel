import { Vector3 } from "three";
import { it, expect } from "vitest";
import type { GeometryPreviewGroup } from "./geometryPreview";
import { refineWheelFinish } from "./wheelFinish";

function sample(
  options: { scale?: number; oneSided?: boolean; noWeb?: boolean; openWall?: boolean; deep?: boolean } = {},
) {
  const radius = options.scale ?? 1,
    hub = new Vector3(-20, 15, 8);
  const along = new Vector3(1, 2, 0).normalize(),
    up = new Vector3(0, 0, 1);
  const frame = { along, up, across: up.clone().cross(along) };
  const vertices: number[] = [],
    faces: number[] = [],
    original: number[] = [];
  const group = (name: string): GeometryPreviewGroup => ({
    id: "wheel:group:0:" + name,
    name,
    source: null,
    faceIndices: [],
  });
  const tread = group("tread"),
    lip = group("lip"),
    rim = group("rim"),
    shoulder = group("shoulder"),
    web = group("web");
  const sets = {
    flange: [] as number[],
    bevel: [] as number[],
    wall: [] as number[],
    cap: [] as number[],
    other: [] as number[],
  };
  for (let sector = 0; sector < 8; sector++)
    for (const side of [-1, 1]) {
      const theta = ((sector + 0.5) * Math.PI) / 4;
      const radial = along.clone().multiplyScalar(Math.cos(theta)).addScaledVector(up, Math.sin(theta));
      const tangent = up.clone().multiplyScalar(Math.cos(theta)).addScaledVector(along, -Math.sin(theta));
      function strip(
        part: GeometryPreviewGroup,
        set: number[],
        r: number,
        dr: number,
        z: number,
        dz: number,
        label = 3,
      ) {
        const f = original.length;
        part.faceIndices.push(f);
        set.push(f);
        original.push(label);
        for (const [u, v, h] of [
          [r, 0, z],
          [r, 0.002, z],
          [r + dr, 0, z + dz],
        ]) {
          faces.push(vertices.length / 3);
          vertices.push(
            ...hub
              .clone()
              .addScaledVector(radial, u * radius)
              .addScaledVector(tangent, v * radius)
              .addScaledVector(frame.across, side * h * radius)
              .toArray(),
          );
        }
      }
      strip(web, sets.other, 0.18, 0.27, 0.08, 0, 1);
      if (!options.oneSided || side > 0) strip(shoulder, sets.flange, 0.75, 0.009, 0.14, 0, 1);
      strip(shoulder, sets.other, 0.8, 0.01, 0.16, 0, 1);
      strip(lip, sets.bevel, 0.746, 0.002, 0.13, 0.005);
      if (!options.openWall || sector !== 7) strip(rim, sets.wall, 0.67, 0, 0.11, options.deep ? 0.09 : 0.03);
      strip(rim, sets.cap, 0.67, 0.012, 0.125, 0);
      strip(rim, sets.other, 0.67, 0.012, 0.14, 0);
      strip(rim, sets.other, 0.6, 0.12, 0.125, 0);
      strip(rim, sets.other, 0.67, 0, 0.11, 0.03, 0);
    }
  const labels = Uint8Array.from(original);
  const groups = options.noWeb ? [tread, lip, rim, shoulder] : [tread, lip, rim, shoulder, web];
  refineWheelFinish({ vertices, faces }, groups, labels, frame, tread, hub, radius);
  const tones = (fs: number[]) => new Set(fs.map((f) => labels[f]));
  expect(sets.other.every((f) => labels[f] === original[f])).toBe(true);
  return { flange: tones(sets.flange), wall: tones(sets.wall), cap: tones(sets.cap), bevel: tones(sets.bevel) };
}

it("keeps the flange metal and follows slot walls to their recessed face at different scales", () => {
  for (const scale of [0.1, 1, 32])
    expect(sample({ scale })).toEqual({
      flange: new Set([3]),
      wall: new Set([1]),
      cap: new Set([1]),
      bevel: new Set([1]),
    });
});

it("leaves partial rings, missing webs and deep slots alone", () => {
  for (const options of [{ oneSided: true }, { noWeb: true }, { openWall: true }, { deep: true }]) {
    const result = sample(options);
    expect(result.flange).toEqual(new Set([options.oneSided ? 1 : 3]));
    for (const part of [result.wall, result.cap, result.bevel]) expect(part).toEqual(new Set([3]));
  }
});
