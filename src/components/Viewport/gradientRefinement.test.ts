import { expect, it } from "vitest";
import { BufferGeometry } from "three";
import { brushBuffers } from "./brushBuffers";
import { useAppStore } from "../../store/appStore";
import { PaintTool, type GradientHit, type MeshData } from "../../types/mesh";
import { applyRefinedBrush, remapPendingHits } from "./gradientRefinement";

const mesh: MeshData = {
  vertices: [0,0,0, 1,0,0, 0,1,0, .5,0,0], faces: [0,3,2, 0,1,2, 3,1,2],
  segmentLabels: [7,8,7], faceColors: Array(12).fill(255), faceCount: 3,
  segments: [], bbox: { min: [0,0,0], max: [1,1,0] }, tabId: 3,
};

it("remaps a queued drag to the matching child even on coincident shells", () => {
  const hits: GradientHit[] = [
    { faceId: 0, point: [.75,.1,0] }, { faceId: 0, point: [.1,.1,0] }, { faceId: 1, point: [.75,.1,0] },
  ];
  remapPendingHits(mesh, [0], hits);
  expect(hits.map(hit => hit.faceId)).toEqual([2,0,1]);
});

it("applies a native brush mesh without changing plate ownership, framing or tool settings", () => {
  const before = { ...mesh, faceCount: 2, faces: [0,1,2,0,1,2], vertices: mesh.vertices.slice(0,9),
    segmentLabels: [7,8], faceColors: [12,34,56,255, 0,0,0,255],
    segments: [{id: 7, name: "A", color: null, faceCount: 1}] };
  useAppStore.getState().setMeshData(before);
  useAppStore.setState({ activeTool: PaintTool.Brush, brushRadius: 2, hiddenSegments: new Set([8]), gradientEnabled: true });
  const prior = useAppStore.getState();
  const context = { tool: PaintTool.Brush, radius: .5, points: [{ faceId: 2, point: [.7,.1,0] }], stops: prior.gradientStops, wholeRegion: false };
  const metadata = new TextEncoder().encode(JSON.stringify([context, true]));
  const bytes = new ArrayBuffer(68 + metadata.length);
  new Uint32Array(bytes, 0, 5).set([2,3,1,1,1]);
  new Float32Array(bytes, 20, 3).set([.5,0,0]);
  new Uint32Array(bytes, 32, 8).set([0,0,3,2,3,1,2,0]);
  new Uint8Array(bytes, 64, 4).set([255,0,0,255]);
  new Uint8Array(bytes, 68).set(metadata);
  const eraser: GradientHit = { faceId: 0, point: [.75,.1,0] };
  const seed = { faceIndex: 0, x: .75, y: .1, z: 0 };
  const suggested = { ...seed, faceIndex: 1 };
  useAppStore.setState({seedPoints: [seed], suggestedSeeds: [seed, suggested],
    multiviewRegions: [{seed, faceIndices:[0], faceCount:1,boundaryEdges:[]}]});
  const lasso = {points: [seed], faces:[0]};
  expect(applyRefinedBrush(bytes, [eraser], null, lasso)).toBe(1);
  expect(eraser.faceId).toBe(2);
  const after = useAppStore.getState();
  expect(lasso.faces).toEqual([2]);
  expect(after.seedPoints).toEqual([{...seed,faceIndex:2}]);
  expect(seed.faceIndex).toBe(0);
  expect(after.suggestedSeeds.map(s => s.faceIndex)).toEqual([2,1]);
  expect(after.multiviewRegions[0]).toMatchObject({faceCount:2, faceIndices:[0,2],seed:{faceIndex:2}});
  expect(after.meshData?.bbox).toBe(prior.meshData?.bbox);
  expect(after.meshData?.faceCount).toBe(3);
  expect(Array.from(after.meshData!.faces)).toEqual(mesh.faces);
  expect(Array.from(after.meshData!.faceColors)).toEqual([255,0,0,255,0,0,0,255,12,34,56,255]);
  expect(after.meshData?.hasProjectionPaint).toBe(true);
  expect(after.segments[0].faceCount).toBe(2);
  expect(before.faces).toEqual([0,1,2,0,1,2]);
  expect(() => applyRefinedBrush(bytes, [], null)).toThrow();
  expect(after.tabEpoch).toBe(prior.tabEpoch);
  expect(after.hiddenSegments).toBe(prior.hiddenSegments);
  expect(after.gradientContext).toEqual(context);
  expect(after.brushRadius).toBe(2);
  expect(after.paintDirty && after.canUndo && after.gradientEnabled).toBe(true);
  expect(after.historyVersion).toBe(prior.historyVersion + 1);

  // A corrupt last colour row must not partially update any reused face.
  const geometry = new BufferGeometry();
  geometry.userData.pickSnapshot = true;
  brushBuffers.set(after.meshData!.faces, {base: new BufferGeometry(), geometry, colors: after.meshData!.faceColors});
  const malformed = bytes.slice(0);
  new Uint32Array(malformed, 0, 5).set([3,4,1,1,1]);
  new Uint32Array(malformed, 32, 8).set([0,0,4,2,4,1,2,10]);
  expect(() => applyRefinedBrush(malformed, [], null)).toThrow("Invalid gradient face");
  expect(Array.from(after.meshData!.faces)).toEqual(mesh.faces);
  expect(useAppStore.getState().historyVersion).toBe(after.historyVersion);
});
