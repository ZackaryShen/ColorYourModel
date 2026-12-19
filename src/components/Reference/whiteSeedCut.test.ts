import { describe, expect, it } from "vitest";
import { whiteSeedCut } from "./whiteSeedCut";

function strip(width: number, height: number, keep: (x: number, y: number) => boolean,
  point: (x: number, y: number) => number[] = (x, y) => [x, y, 0]) {
  const vertices: number[] = [];
  const indices: number[] = [];
  const columns: number[][] = Array.from({length: width}, () => []);
  for (let y = 0; y <= height; y++) {
    for (let x = 0; x <= width; x++) vertices.push(...point(x, y));
  }
  for (let x = 0; x < width; x++) {
    for (let y = 0; y < height; y++) {
      if (!keep(x, y)) continue;
      const a = y * (width + 1) + x;
      const b = a + 1, c = a + width + 1, d = c + 1;
      columns[x].push(indices.length / 3, indices.length / 3 + 1);
      indices.push(a, b, d, a, d, c);
    }
  }
  return {
    v: Float32Array.from(vertices), f: Uint32Array.from(indices),
    faces: columns.flat(), columns,
  };
}

describe("whiteSeedCut", () => {
  it("splits where a narrow neck connects two otherwise flat plates", () => {
    const {v, f, faces, columns} = strip(14, 7, (x, y) => x < 6 || x >= 8 || y === 3);
    const cut = whiteSeedCut(v, f, faces, columns[1], columns[12]);
    expect(cut).toEqual(expect.arrayContaining(columns.slice(0, 6).flat()));
    for (const face of columns.slice(8).flat()) expect(cut).not.toContain(face);
    expect(cut.length).toBeGreaterThan(columns[1].length);
  });

  it("follows a sustained crease, independent of scale and seed order", () => {
    const width = 20;
    const {v, f, faces, columns} = strip(width, 6, () => true,
      (x, y) => [Math.min(x, width / 2), y, Math.max(0, x - width / 2)]);
    const positive = [...columns[3], ...columns[5]], negative = [...columns[14], ...columns[16]];
    const expected = columns.slice(0, width / 2).flat();
    expect(whiteSeedCut(v, f, faces, positive, negative)).toEqual(expected);
    expect(whiteSeedCut(v.map(x => x * 1000), f, faces, positive.slice().reverse(), negative)).toEqual(expected);
    expect(whiteSeedCut(v, f, faces, negative, positive)).toEqual(columns.slice(width / 2).flat());
  });

  it("declines to invent a seam across the middle of a uniform plate", () => {
    const {v, f, faces, columns} = strip(14, 7, () => true);
    expect(whiteSeedCut(v, f, faces, columns[1], columns[12])).toEqual([]);
  });

  it("rejects conflicting and out-of-region seeds or invalid faces", () => {
    const {v, f, faces, columns} = strip(8, 2, () => true);
    const positive = columns[0], negative = columns[7];
    expect(whiteSeedCut(v, f, faces, positive, [])).toEqual([]);
    expect(whiteSeedCut(v, f, faces, positive, [...negative, positive[0]])).toEqual([]);
    expect(whiteSeedCut(v, f, faces.slice(0, -1), positive, negative)).toEqual([]);
    expect(whiteSeedCut(v, f, [...faces, faces[0]], positive, negative)).toEqual([]);
    expect(whiteSeedCut(v, f, [...faces, f.length], positive, negative)).toEqual([]);
    expect(whiteSeedCut(v, f.map((x, i) => i ? x : v.length), faces, positive, negative)).toEqual([]);
  });

  it("returns global face IDs and leaves unrelated shells in the parent", () => {
    const v = new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 2, 0, 0, 3, 0, 0, 2, 1, 0]);
    const f = new Uint32Array([4, 5, 6, 0, 1, 2, 1, 0, 3]);
    expect(whiteSeedCut(v, f, [2, 0, 1], [1, 1], [2, 2])).toEqual([1]);
    expect(whiteSeedCut(v, f, [2, 0, 1], [1, 0], [2])).toEqual([]);
  });

  it("requires an edge path between the seed classes, including external incidences", () => {
    const v = new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, -1, 0, -1, 0, 0]);
    const f = new Uint32Array([0, 1, 2, 1, 0, 3, 0, 1, 4, 0, 4, 5]);
    expect(whiteSeedCut(v, f.slice(0, 6), [0, 1], [0], [1])).toEqual([0]);
    expect(whiteSeedCut(v, f, [0, 1], [0], [1])).toEqual([]);
    expect(whiteSeedCut(v, f, [0, 3], [0], [3])).toEqual([]);
    const duplicates = new Uint32Array([0, 1, 2, 1, 0, 2]);
    expect(whiteSeedCut(v, duplicates, [0, 1], [0], [1])).toEqual([]);
  });
});
