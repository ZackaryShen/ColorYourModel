import { expect, it } from "vitest";
import { outlineTopology } from "./outlineTopology";
import { outlineQueries } from "./outlineQueries";

it("separates anchor and secondary outlines and excludes hidden faces in colour selections", () => {
  const query = outlineQueries({
    vertices: new Float32Array([0,0,0, 1,0,0, 0,1,0, 1,1,0]),
    faces: new Uint32Array([0,1,2, 2,1,3]),
    segmentLabels: new Uint32Array([7,8]),
  });
  expect(query({ labels: [7,8], hidden: [] }).map(line => line.length)).toEqual([18,18]);
  expect(query({ labels: [7,8], hidden: [7] }).map(line => line.length)).toEqual([0,18]);
  const selected = new Uint32Array([0,1]);
  expect(query({ selected, hidden: [] })[0]).toHaveLength(24);
  expect(query({ selected, hidden: [8] })[0]).toHaveLength(18);
});

it("ignores split-normal seams but keeps the outer and differently selected edges", () => {
  const mesh = {
    vertices: [0,0,0, 1,0,0, 0,1,0, 1,0,0, 0,1,0, 1,1,0],
    faces: [0,1,2, 4,3,5],
  };
  const topology = outlineTopology(mesh);
  expect(topology.boundary([0, 1], () => true)).toHaveLength(4 * 6);
  expect(topology.boundary([0], face => face === 0)).toHaveLength(3 * 6);
  expect(mesh.faces).toEqual([0,1,2, 4,3,5]);
});

it("checks every neighbour at a non-manifold edge", () => {
  const topology = outlineTopology({
    vertices: [0,0,0, 1,0,0, 0,1,0, 0,-1,0, 0,0,1],
    faces: [0,1,2, 1,0,3, 0,1,4],
  });
  expect(topology.boundary([0], face => face !== 2)).toHaveLength(3 * 6);
  expect(topology.boundary([0], () => true)).toHaveLength(2 * 6);
});
