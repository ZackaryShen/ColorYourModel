import { describe, expect, it } from "vitest";
import { OrthographicCamera } from "three";
import { MeshBVH } from "three-mesh-bvh";
import { createPreviewGeometry } from "../TexturePreview/previewGeometry";
import { pick, type Point } from "./referenceGeometry";
import {
  buildSemanticParts,
  findMostlyVisibleSemanticParts,
  findVisibleSemanticParts,
  selectSemanticContour,
  thinPartViews,
} from "./semanticGeometry";

describe("semantic model geometry", () => {
  it("assigns stable whole-part IDs without making hidden faces editable", async () => {
    // Faces 0 and 2 are separate from 1, while faces 2 and 3 share a vertex with 0.
    const indices = [0, 1, 2, 3, 4, 5, 1, 2, 6, 2, 6, 7];
    const topology = await buildSemanticParts(indices, 8, [1, 3]);
    expect([...topology.faceToPart]).toEqual([1, 2, 1, 1]);
    expect(topology.parts).toEqual(new Map([[1, [3]], [2, [1]]]));
  });

  it("labels only first-hit parts and preserves an anchor on each actual part", async () => {
    const topology = await buildSemanticParts([0, 1, 2, 3, 4, 5, 6, 7, 8], 9, [0, 1, 2]);
    const hit = ([x, y]: Point) => y < 0.65 ? (x < 0.5 ? 0 : 2) : null;
    const markers = await findVisibleSemanticParts(topology, hit, undefined, 10);
    expect(new Set(markers.map(({ id }) => id))).toEqual(new Set([1, 3]));
    for (const marker of markers) {
      expect(topology.faceToPart[hit(marker.point)!]).toBe(marker.id);
    }
  });

  it("requires half the projected silhouette to be visible for a whole-part suggestion", async () => {
    const vertices = [
      -0.92,-0.72,0, -0.16,-0.72,0, -0.16,0.72,0, -0.92,0.72,0,
      0.5,0.45,0, 0.68,0.45,0, 0.68,0.65,0, 0.5,0.65,0,
      -0.90,-0.9,1, -0.41,-0.9,1, -0.41,0.9,1, -0.90,0.9,1,
    ];
    const faces = [0,1,2, 0,2,3, 4,5,6, 4,6,7, 8,9,10, 8,10,11];
    const topology = await buildSemanticParts(faces, 12, [0,1,2,3]);
    const geometry = createPreviewGeometry(vertices, faces);
    const tree = new MeshBVH(geometry, { indirect: true });
    const camera = new OrthographicCamera(-1, 1, 1, -1, 0.01, 10);
    camera.position.z = 2;
    camera.updateMatrixWorld();
    const hit = (p: Point) => pick(tree, camera, p)?.faceIndex ?? null;
    const markers = await findVisibleSemanticParts(topology, hit);
    expect(markers.map(marker => marker.id)).toEqual([1,2]);
    expect(await findMostlyVisibleSemanticParts({ vertices, faces }, topology, markers, camera, hit))
      .toEqual(new Set([2]));
    geometry.dispose();
  });

  it("selects only the visible connected patch with a matching target anchor", async () => {
    const vertices = [-1,-1,0, 1,-1,0, 1,1,0, -1,1,0, -1,-1,-1, 1,-1,-1, 1,1,-1];
    const faces = [0,1,2, 0,2,3, 4,5,6];
    const topology = await buildSemanticParts(faces, 7, [0,1,2]);
    const geometry = createPreviewGeometry(vertices, faces);
    const tree = new MeshBVH(geometry, { indirect: true });
    const camera = new OrthographicCamera(-1, 1, 1, -1, 0.01, 10);
    camera.position.z = 2;
    camera.updateMatrixWorld();
    const contour: Point[] = [[0.5, 0.5], [0.99, 0.5], [0.99, 0.99], [0.5, 0.99]];
    const select = (anchor: Point, partIds: number[]) => selectSemanticContour(
      { vertices, faces }, topology, geometry, tree, [0,1,2], camera, contour, anchor, partIds,
    );
    expect(await select([0.8, 0.8], [1])).toEqual([0]);
    expect(await select([0.8, 0.8], [])).toEqual([0]);
    expect(await select([0.8, 0.8], [2])).toEqual([]);
    expect(await select([0.8, 0.8], [999])).toEqual([]);
    expect(await select([0.2, 0.2], [1])).toEqual([]);
    expect(pick(tree, camera, [0.8, 0.8])?.faceIndex).toBe(0);
    const edgeContour: Point[] = [[0.01, 0.01], [0.9, 0.01], [0.9, 0.55], [0.01, 0.55]];
    expect(await selectSemanticContour({ vertices, faces }, topology, geometry, tree, [0,1,2],
      camera, edgeContour, [0.8, 0.4], [1])).toEqual([1]);
    geometry.dispose();
  });

  it("keeps the assembly context visible to the ray but unavailable to the editable contour", async () => {
    const vertices = [-1,-1,0, 1,-1,0, 1,1,0, -1,1,0, -1,-1,1, 1,-1,1, 1,1,1];
    const faces = [0,1,2, 0,2,3, 4,5,6];
    const topology = await buildSemanticParts(faces, 7, [0,1]);
    const geometry = createPreviewGeometry(vertices, faces);
    const tree = new MeshBVH(geometry, { indirect: true });
    const camera = new OrthographicCamera(-1, 1, 1, -1, 0.01, 10);
    camera.position.z = 2;
    camera.updateMatrixWorld();
    const contour: Point[] = [[0.01, 0.01], [0.99, 0.01], [0.99, 0.99], [0.01, 0.99]];
    expect(pick(tree, camera, [0.8, 0.8])?.faceIndex).toBe(2);
    expect(await selectSemanticContour({ vertices, faces }, topology, geometry, tree, [0,1,2],
      camera, contour, [0.8, 0.8], [])).toEqual([]);
    expect(await selectSemanticContour({ vertices, faces }, topology, geometry, tree, [0,1,2],
      camera, contour, [0.2, 0.2], [])).toEqual([1]);
    geometry.dispose();
  });

  it("shows both broad sides of a thin part with its longest edge horizontal", () => {
    const flat = thinPartViews({ min: [20, 40, 0], max: [120, 215, 14] });
    expect(flat?.map(({ direction, up }) => [direction.toArray(), up.toArray()])).toEqual([
      [[0, 0, 1], [1, 0, 0]],
      [[0, 0, -1], [1, 0, 0]],
    ]);
    expect(thinPartViews({ min: [0, 0, 0], max: [100, 80, 74] })).toBeNull();
    expect(thinPartViews({ min: [0, 0, 0], max: [100, 1, 1] })).toBeNull();
  });

  it("turns a rolled asymmetric plate so its wide edge is upright", () => {
    const angle = Math.PI / 6;
    const vertices = [-5, -2, 0, 5, -2, 0, -2, 2, 0, 2, 2, 0].reduce<number[]>((result, _, index, input) => {
      if (index % 3 === 0) {
        const [x, y] = input.slice(index, index + 2);
        result.push(x * Math.cos(angle) - y * Math.sin(angle), x * Math.sin(angle) + y * Math.cos(angle), 0);
      }
      return result;
    }, []);
    const views = thinPartViews({ min: [-6, -5, 0], max: [6, 5, 0.2] }, vertices);
    expect(views?.[0].up.x).toBeCloseTo(Math.sin(angle));
    expect(views?.[0].up.y).toBeCloseTo(-Math.cos(angle));
  });

  it("adds two oblique views when a shallow part has appreciable side relief", () => {
    const cover = thinPartViews({ min: [0, 0, 0], max: [200, 195, 44] });
    expect(cover).toHaveLength(4);
    const directions = cover?.map(({ direction }) => direction.toArray()) ?? [];
    expect(directions.slice(0, 2)).toEqual([[0, 0, 1], [0, 0, -1]]);
    expect(directions[2][2]).toBeCloseTo(0.5);
    expect(directions[3][2]).toBeCloseTo(-0.5);
    expect(directions[2][1]).toBeCloseTo(-Math.sqrt(3) / 2);
    expect(directions[3][1]).toBeCloseTo(-Math.sqrt(3) / 2);
  });

  it("stops topology work when an analysis is cancelled", async () => {
    await expect(buildSemanticParts([0, 1, 2], 3, [0], () => false))
      .rejects.toMatchObject({ name: "AbortError" });
  });

  it("does not jump to a distant patch when the picked triangle centre is outside the outline", async () => {
    const vertices = [-0.98,0.25,0, -0.72,-0.9,0, 0.5,0.9,0, 0.91,-0.16,0, 0.98,-0.24,0];
    const faces = [0,1,2, 2,3,4];
    const topology = await buildSemanticParts(faces, 5, [0,1]);
    const geometry = createPreviewGeometry(vertices, faces);
    const tree = new MeshBVH(geometry, { indirect: true });
    const camera = new OrthographicCamera(-1, 1, 1, -1, 0.01, 10);
    camera.position.z = 2;
    camera.updateMatrixWorld();
    const contour: Point[] = [[0,0.38], [0.98,0.38], [0.98,0.44], [0,0.44]];
    const anchor: Point = [0.06,0.42];
    expect(pick(tree, camera, anchor)?.faceIndex).toBe(0);
    expect(await selectSemanticContour({ vertices, faces }, topology, geometry, tree, [0,1],
      camera, contour, anchor, [1])).toEqual([]);
    geometry.dispose();
  });
});
