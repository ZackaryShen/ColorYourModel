import { expect, it } from "vitest";
import { BufferAttribute, BufferGeometry, DoubleSide, Mesh, MeshBasicMaterial, Raycaster, Vector3 } from "three";
import { expandShell, raycastBlocks } from "./renderShell";

function indexed(n: number) {
  const base = new BufferGeometry();
  const vertices = new Float32Array(n * 12);
  const indices = new Uint32Array(n * 6);
  for (let i = 0; i < n; ++i) {
    const x = 2 * i;
    vertices.set([x, 0, 0, x + 1, 0, 0.25, x, 1, 0, x + 1, 1, 1.5], i * 12);
    indices.set(
      [0, 1, 2, 2, 1, 3].map((v) => v + i * 4),
      i * 6
    );
  }
  base.setAttribute("position", new BufferAttribute(vertices, 3));
  base.setIndex(new BufferAttribute(indices, 1));
  base.computeBoundingSphere();
  return base;
}

it("matches area-weighted normals and exact face IDs while preserving blank reserve", () => {
  const base = indexed(93);
  const shell = expandShell(base, 200);
  base.computeVertexNormals();
  const reference = base.toNonIndexed();
  const pos = shell.getAttribute("position");
  const normal = shell.getAttribute("normal");
  expect(pos.count).toBe(600);
  expect(shell.drawRange).toEqual({ start: 0, count: 558 });
  expect(shell.boundingSphere).toEqual(base.boundingSphere);
  for (let i = 0; i < 558; i++) {
    const read = (k: string) => new Vector3().fromBufferAttribute(reference.getAttribute(k), i);
    expect(new Vector3().fromBufferAttribute(pos, i)).toEqual(read("position"));
    expect(new Vector3().fromBufferAttribute(normal, i).distanceTo(read("normal"))).toBeLessThan(3e-5);
  }
  expect(normal.array.byteLength).toBe(600 * 3 * 2);
});

it("picks exact transformed faces before the BVH and respects draw range and layers", () => {
  const mesh = new Mesh(expandShell(indexed(515), 1200), new MeshBasicMaterial({ side: DoubleSide }));
  mesh.position.set(8, -4, 0);
  mesh.scale.set(1.5, 0.75, 1);
  mesh.updateMatrixWorld();
  const ray = new Raycaster(new Vector3(), new Vector3(0, 0, -1));
  for (const id of [0, 1, 63, 64, 127, 128, 129, 513, 514, -1]) {
    ray.ray.origin.set(8 + (id * 2 + 0.2) * 1.5, -3.84, 4);
    const read = (h: { distance: number; faceIndex?: number | null }[]) => h.map((v) => [v.distance, v.faceIndex]);
    expect(read(raycastBlocks(ray, mesh))).toEqual(read(ray.intersectObject(mesh, false)));
    expect(mesh.geometry.drawRange).toEqual({ start: 0, count: 3090 });
  }
  ray.ray.origin.set(8.3, -3.84, 4);
  mesh.geometry.setDrawRange(3, 3090 - 3);
  expect(raycastBlocks(ray, mesh)).toHaveLength(0);
  mesh.geometry.setDrawRange(0, 3090);
  expect(raycastBlocks(ray, mesh)).toHaveLength(1);
  mesh.layers.set(3);
  expect(raycastBlocks(ray, mesh)).toHaveLength(0);
});

it("retains a reference shell with unquantized shading normals for comparison", () => {
  const base = indexed(17);
  const shell = expandShell(base, 40, false);
  base.computeVertexNormals();
  const normal = shell.getAttribute("normal");
  expect(normal.normalized).toBe(false);
  expect(normal.array).toBeInstanceOf(Float32Array);
  expect(normal.array.slice(0, 34 * 9)).toEqual(base.toNonIndexed().getAttribute("normal").array);
});
