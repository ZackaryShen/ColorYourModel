import { describe, it, expect } from "vitest";
import {
  hasEyeRelief,
  inside,
  transfer,
  isSimple,
  selectVisible,
  connectedSurface,
  estimateGlobeRadius,
} from "./referenceGeometry";
import {
  BufferGeometry,
  Float32BufferAttribute,
  OrthographicCamera,
} from "three";
import { MeshBVH } from "three-mesh-bvh";

describe("reference patch", () => {
  it("detects a protruding eye against a sloping cheek, but leaves a plain cheek uncut", () => {
    const depth = (x: number, y: number) => x * 0.2 + y * 0.4;
    expect(estimateGlobeRadius([0.5, 0.5], 0.1, ([x, y]) => depth(x, y))).toBe(
      0,
    );
    const radius = estimateGlobeRadius([0.5, 0.5], 0.1, ([x, y]) => {
      const d = Math.hypot(x - 0.5, y - 0.5);
      return depth(x, y) + Math.sqrt(Math.max(0, 0.035 ** 2 - d * d));
    });
    expect(radius).toBeGreaterThan(0.027);
    expect(radius).toBeLessThan(0.043);
  });
  it("keeps the cheek connected across duplicated STL vertices and drops a foreground island", () => {
    const mesh = {
      vertices: [
        0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 2, 0, 1, 3, 0, 1,
        2, 1, 1,
      ],
      faces: [0, 1, 2, 3, 4, 5, 6, 7, 8],
    };
    expect(connectedSurface(mesh, [0, 1, 2], 0).sort()).toEqual([0, 1]);
    expect(connectedSurface(mesh, [0, 1, 2], null).sort()).toEqual([0, 1]);
    expect(connectedSurface(mesh, [0, 1, 2], 2, true).sort()).toEqual([0, 1, 2]);
  });
  it("keeps shuffled BVH triangles mapped to the original model face IDs", () => {
    const geometry = new BufferGeometry(),
      positions: number[] = [],
      ids: number[] = [];
    for (let i = 0; i < 32; i++) {
      const x = ((i * 13) % 32) / 16 - 1;
      positions.push(x, -0.2, 0, x + 0.05, -0.2, 0, x, 0.2, 0);
      ids.push(97 + i);
    }
    geometry.setAttribute("position", new Float32BufferAttribute(positions, 3));
    const camera = new OrthographicCamera(-1, 1, 1, -1, 0.01, 100);
    camera.position.z = 2;
    camera.updateMatrixWorld();
    const x = (positions[7 * 9] + 1) / 2;
    const tree = new MeshBVH(geometry, { indirect: true, maxLeafTris: 2 });
    const cache = {
      centers: new Float64Array(ids.length * 2).fill(NaN),
      visibility: new Uint8Array(ids.length),
    };
    const polygon: [number, number][] = [
      [x, 0.3], [x + 0.027, 0.3], [x + 0.027, 0.7], [x, 0.7],
    ];
    expect(selectVisible(geometry, tree, ids, camera, polygon, new Set())).toEqual([104]);
    expect(selectVisible(geometry, tree, ids, camera, polygon, new Set(), [], cache)).toEqual([104]);
    expect(cache.visibility[7]).toBe(1);
    expect(selectVisible(geometry, tree, ids, camera, polygon, new Set([104]), [], cache)).toEqual([]);
    expect(selectVisible(geometry, tree, ids, camera, polygon, new Set(), [], cache)).toEqual([104]);
  });
  it("transfers normalised contours using both eyes and the source aspect ratio", () => {
    expect(
      transfer(
        [
          [0.4, 0.5],
          [0.5, 0.6],
        ],
        [0.4, 0.5],
        [0.3, 0.5],
        0.5,
        2,
      ),
    ).toEqual([
      [0.3, 0.5],
      [0.35, 0.525],
    ]);
  });
  it("rejects crossed contours", () => {
    expect(
      isSimple([
        [0, 0],
        [1, 1],
        [1, 0],
        [0, 1],
      ]),
    ).toBe(false);
  });
  it("rejects zero-length and non-adjacent touching edges", () => {
    expect(
      isSimple([
        [0.1, 0.1],
        [0.4, 0.1],
        [0.4, 0.1],
        [0.4, 0.4],
        [0.1, 0.4],
      ]),
    ).toBe(false);
    expect(
      isSimple([
        [0.1, 0.1],
        [0.4, 0.1],
        [0.3, 0.3],
        [0.5, 0.4],
        [0.4, 0.5],
        [0.3, 0.3],
      ]),
    ).toBe(false);
    expect(
      isSimple([
        [0, 0],
        [1, 0],
        [1, 1],
        [0.5, 0],
        [0, 1],
      ]),
    ).toBe(false);
  });
  it("selects only front-facing visible triangles under a contour", () => {
    const geometry = new BufferGeometry();
    geometry.setAttribute(
      "position",
      new Float32BufferAttribute(
        [-1, -1, 0, 1, -1, 0, 0, 1, 0, -1, -1, -1, 1, -1, -1, 0, 1, -1],
        3,
      ),
    );
    const camera = new OrthographicCamera(-1, 1, 1, -1, 0.01, 100);
    camera.position.z = 2;
    camera.updateMatrixWorld();
    const faceIndices = selectVisible(
      geometry,
      new MeshBVH(geometry, { indirect: true }),
      [0, 1],
      camera,
      [
        [0, 0],
        [1, 0],
        [1, 1],
        [0, 1],
      ],
      new Set(),
    );
    expect(faceIndices).toEqual([0]);
    expect(
      inside(
        [0.5, 0.5],
        [
          [0, 0],
          [1, 0],
          [0, 1],
        ],
      ),
    ).toBeDefined();
  });
});

it("requires two-scale relief around the eye and rejects a cheek or a single crease", () => {
  const center: [number, number] = [0.45, 0.35];
  const plane = ([x,y]: [number, number]) => 0.8*x - 0.2*y;
  const bump = ([x,y]: [number, number]) => Math.sqrt(Math.max(0, 0.025**2 - (x-center[0])**2 - (y-center[1])**2));
  for (const sign of [-1,1]) expect(hasEyeRelief(center, 0.3, p => plane(p) + sign*bump(p))).toBe(true);
  expect(hasEyeRelief(center, 0.3, plane)).toBe(false);
  expect(hasEyeRelief(center, 0.3, ([x,y]) => (x-center[0])**2 - (y-center[1])**2)).toBe(false);
});
