import { describe, expect, it } from "vitest";
import { BufferAttribute, BufferGeometry, DoubleSide, Matrix4, Ray, Vector3 } from "three";
import { MeshBVH } from "three-mesh-bvh";
import { buildBrushShells } from "./brushShells";
import { SurfaceGuide } from "./surfaceGuide";
import { visibleSurface } from "./surfacePick";

function plates(overlap = false) {
  const vertices = [
    -0.9, -0.8, 0, -0.04, -0.8, 0, -0.04, 0.8, 0, -0.9, 0.8, 0, 0.04, -0.8, 0, 0.9, -0.8, 0, 0.9, 0.8, 0, 0.04, 0.8,
    0,
  ];
  if (overlap)
    for (let i = 12; i < 24; i += 3) {
      vertices[i] = vertices[i - 12];
      vertices[i + 2] = 0.1;
    }
  const geometry = new BufferGeometry();
  geometry.setAttribute("position", new BufferAttribute(new Float32Array(vertices), 3));
  const faces = new Uint32Array([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7]);
  geometry.setIndex(new BufferAttribute(faces, 1));
  const tree = new MeshBVH(geometry, { indirect: true } as never);
  return { tree, geometry, shells: buildBrushShells(faces, 8) };
}

describe("gradient shell membership", () => {
  it("joins every face sharing an edge but never a point contact", () => {
    const ids = buildBrushShells(new Uint32Array([0, 1, 2, 2, 1, 3, 1, 2, 4, 4, 5, 6, 7, 6, 5]), 8);
    expect(ids[0]).toBe(ids[1]);
    expect(ids[0]).toBe(ids[2]);
    expect(ids[2]).not.toBe(ids[3]);
    expect(ids[3]).toBe(ids[4]);
    expect(buildBrushShells(new Uint32Array([0, 1, 2, 3, 2, 1]), 4)).toHaveLength(0);
  });
  it("keeps a separate coplanar plate outside the trace across a 0.08 mm gap", () => {
    const { tree, shells } = plates();
    const guide = new SurfaceGuide(
      200,
      200,
      2,
      new Matrix4(),
      (ray) => tree.raycastFirst(ray, DoubleSide) ?? undefined,
      (id) => shells[id]
    );
    const a = { point: [-0.1, -0.4, 0] as [number, number, number], faceId: 0 };
    const b = { point: [-0.1, 0.4, 0] as [number, number, number], faceId: 0 };
    guide.extend([a, b], 0.24, 100, Infinity);
    expect([89, 99, 109].map((x) => guide.coverage(x, 99))).toEqual([255, 0, 0]);
    guide.extend(
      [a, b, { point: [0.1, 0.4, 0], faceId: 3 }, { point: [0.1, -0.4, 0], faceId: 3 }],
      0.24,
      100,
      Infinity
    );
    expect(guide.coverage(109, 99)).toBe(255);
  });
  it("sees the correct surface through a hidden region", () => {
    const { tree, geometry } = plates(true);
    const ray = new Ray(new Vector3(-0.45, 0.25, -1), new Vector3(0, 0, 1));
    const sample = (hidden: number[]) => visibleSurface(tree, geometry, new Set(hidden), [7, 7, 21, 21])(ray);
    expect(sample([])?.point.z).toBeCloseTo(0);
    expect(sample([7])?.point.z).toBeCloseTo(0.1);
    expect(sample([7, 21])).toBeUndefined();
  });

  it("cannot jump across a U even when a remote bridge joins the two plates", () => {
    const { geometry } = plates();
    const faces = new Uint32Array([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7, 2, 7, 8, 2, 8, 9, 3, 2, 9, 7, 6, 8]);
    const positions = new Float32Array([...geometry.attributes.position.array, 0.9, 1, 0, -0.9, 1, 0]);
    geometry.setAttribute("position", new BufferAttribute(positions, 3));
    geometry.setIndex(new BufferAttribute(faces, 1));
    const tree = new MeshBVH(geometry, { indirect: true } as never);
    expect(buildBrushShells(faces, 10)).toHaveLength(0);
    const guide = new SurfaceGuide(
      200,
      200,
      2,
      new Matrix4(),
      (ray) => tree.raycastFirst(ray, DoubleSide) ?? undefined
    );
    const a = { point: [-0.1, -0.35, 0] as [number, number, number], faceId: 0 };
    const b = { point: [-0.1, 0.35, 0] as [number, number, number], faceId: 0 };
    guide.extend([a, b], 0.24, 100, Infinity);
    expect([89, 99, 109].map((x) => guide.coverage(x, 99))).toEqual([255, 0, 0]);
    guide.extend(
      [a, b, { point: [0.1, 0.35, 0], faceId: 3 }, { point: [0.1, -0.35, 0], faceId: 3 }],
      0.24,
      100,
      Infinity
    );
    expect(guide.coverage(109, 99)).toBe(255);
  });
});
