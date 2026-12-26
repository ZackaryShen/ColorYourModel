import { describe, expect, it, vi } from "vitest";
import { DoubleSide, Matrix4, PlaneGeometry, Ray } from "three";
import { MeshBVH } from "three-mesh-bvh";
import { SurfaceGuide } from "./surfaceGuide";

describe("brush footprint preview", () => {
  it("casts no depth rays outside the projected brush including its soft edge", () => {
    const pick = vi.fn((ray: Ray) => ({ point: ray.at(1, ray.origin.clone()) }));
    const guide = new SurfaceGuide(100, 100, 2, new Matrix4(), pick);
    guide.extend([{ point: [0, 0, 0], faceId: 0 }], 0.3, 50, Infinity);
    // Radius is 15 pixels plus half a cell for antialiasing.
    let disk = 0;
    for (let y = 1; y < 100; y += 2)
      for (let x = 1; x < 100; x += 2)
        if ((x - 50) ** 2 + (y - 50) ** 2 <= 16 ** 2) disk++;
    expect(pick.mock.calls.length).toBe(disk);
    expect(guide.coverage(49, 49)).toBe(255);
  });

  it("reuses a grid without carrying depth, color or connectivity into the next stroke", () => {
    const clip = new Matrix4();
    const make = (depth: number, cache?: SurfaceGuide["grid"]) =>
      new SurfaceGuide(100, 100, 2, clip, (ray) => ({
        point: ray.at(depth, ray.origin.clone()), faceIndex: 1,
      }), () => 7, cache);
    const draw = (guide: SurfaceGuide, z: number) => {
      guide.extend([{ point: [0, z / 2, z], faceId: 1 }], 0.22, 50, Infinity);
      return guide.rasterize([[231, 36, 0, 255], [12, 66, 90, 255]]);
    };
    const first = make(1);
    const storage = draw(first, 0);
    const next = make(1.65, first.grid);
    const result = draw(next, 0.65);
    expect(result).toBe(storage);
    expect(result).toEqual(draw(make(1.65), 0.65));
    expect(next.coverage(49, 49)).toBe(0);
    expect(next.coverage(49, 33)).toBe(255);
    const incompatible = new SurfaceGuide(100, 100, 3, clip, () => undefined, undefined, next.grid);
    expect(incompatible.grid).not.toBe(next.grid);
  });

  it("paints stop zero on press, then reuses the first sample for the full stroke", () => {
    const pick = vi.fn((ray: Ray) => ({ point: ray.at(1, ray.origin.clone()) }));
    const make = () => new SurfaceGuide(100, 100, 2, new Matrix4(), pick);
    const a = { point: [0, 0, 0] as [number, number, number], faceId: 0 };
    const b = { point: [0.7, 0.2, 0] as [number, number, number], faceId: 0 };
    const staged = make(),
      direct = make();
    const read = (guide: SurfaceGuide) =>
      guide.rasterize([
        [230, 32, 4, 255],
        [10, 25, 123, 255],
      ]);
    staged.extend([a], 0.3, 50, Infinity);
    expect(staged.coverage(49, 49)).toBe(255);
    const offset = (24 * staged.cols + 24) * 4;
    expect([...read(staged).slice(offset, offset + 4)]).toEqual([230, 32, 4, 255]);
    const first = pick.mock.calls.length;
    staged.extend([a, b], 0.3, 50, Infinity);
    const total = pick.mock.calls.length;
    direct.extend([a, b], 0.3, 50, Infinity);
    expect(first).toBeGreaterThan(0);
    expect(pick.mock.calls.length).toBe(total * 2);
    expect(read(staged)).toEqual(read(direct));
  });
  it("clips to visible depth and reuses cells as the stroke grows", () => {
    const mesh = new PlaneGeometry(1, 2);
    const tree = new MeshBVH(mesh);
    const pick = vi.fn((ray: Ray) => tree.raycastFirst(ray, DoubleSide) ?? undefined);
    const guide = new SurfaceGuide(100, 100, 2, new Matrix4(), pick);
    const a = { point: [0, 0, 0] as [number, number, number], faceId: 0 };
    const b = { point: [0.8, 0, 0] as [number, number, number], faceId: 1 };
    expect(guide.extend([a, b], 0.22, 50, Infinity)).toBe(true);
    expect(guide.coverage(49, 49)).toBe(255);
    expect(guide.coverage(73, 49)).toBe(255);
    expect(guide.coverage(83, 49)).toBe(0); // beyond silhouette
    expect(guide.coverage(49, 65)).toBe(0); // beyond radius
    const queries = pick.mock.calls.length;
    guide.extend([a, b, a], 0.22, 50, Infinity);
    expect(pick).toHaveBeenCalledTimes(queries);
    const behind = new SurfaceGuide(100, 100, 2, new Matrix4(), pick);
    behind.extend(
      [
        { ...a, point: [0, 0, 0.7] },
        { ...b, point: [0.8, 0, 0.7] },
      ],
      0.22,
      50,
      Infinity
    );
    expect(behind.coverage(49, 49)).toBe(0);
  });
  it("abandons the expensive path when out of time", () => {
    const guide = new SurfaceGuide(100, 100, 2, new Matrix4(), () => undefined);
    expect(
      guide.extend(
        [
          { point: [0, 0, 0], faceId: 0 },
          { point: [1, 1, 0], faceId: 1 },
        ],
        0.5,
        50,
        -1
      )
    ).toBe(false);
  });
  it("continues after a slow first frame without recasting or double counting", () => {
    const points = [
      [-0.8, 0, 0],
      [0.2, 0, 0],
      [0.2, 0.8, 0],
    ].map((point) => ({
      faceId: 0,
      point: point as [number, number, number],
    }));
    const create = () => {
      const pick = vi.fn((ray: Ray) => ({ point: ray.at(1, ray.origin.clone()) }));
      return { pick, guide: new SurfaceGuide(100, 100, 4, new Matrix4(), pick) };
    };
    const direct = create(),
      sliced = create();
    direct.guide.extend(points, 0.4, 50, Infinity);
    const now = vi.spyOn(performance, "now");
    try {
      for (let frame = 0; frame < 64; frame++) {
        now.mockReturnValueOnce(0).mockReturnValue(2);
        if (sliced.guide.extend(points, 0.4, 50, 1)) break;
      }
    } finally {
      now.mockRestore();
    }
    expect(sliced.pick.mock.calls.length).toBe(direct.pick.mock.calls.length);
    const sample = (g: SurfaceGuide) =>
      g.rasterize([
        [0, 0, 0, 255],
        [240, 240, 240, 255],
      ]);
    expect(sample(sliced.guide)).toEqual(sample(direct.guide));
  });
  it("uses surface distance for a corner and keeps the first hit on a retraced path", () => {
    // 100 px = 2 units. Each sample sits exactly on a cell centre.
    const guide = new SurfaceGuide(100, 100, 4, new Matrix4(), (ray) => ({ point: ray.at(1, ray.origin.clone()) }));
    const hit = (x: number, y: number) => ({
      point: [(x - 50) / 50, (50 - y) / 50, 0] as [number, number, number],
      faceId: 0,
    });
    const a = hit(10, 10),
      b = hit(50, 10),
      c = hit(50, 50);
    const read = (x: number, y: number) => {
      const i = (Math.floor(y / 4) * guide.cols + Math.floor(x / 4)) * 4;
      return [
        ...guide
          .rasterize([
            [240, 0, 0, 255],
            [0, 240, 0, 255],
            [0, 0, 240, 255],
          ])
          .slice(i, i + 4),
      ];
    };
    expect(guide.extend([a, b, c], 0.2, 50, Infinity)).toBe(true);
    expect(read(30, 10)).toEqual([120, 120, 0, 255]);
    expect(read(50, 10)).toEqual([0, 240, 0, 255]);
    expect(read(50, 50)).toEqual([0, 0, 240, 255]);
    // Closer to the vertical leg than the horizontal one.
    expect(read(46, 18)).toEqual([0, 192, 48, 255]);
    expect(guide.extend([a, b, c, b, a], 0.2, 50, Infinity)).toBe(true);
    expect(read(30, 10)).toEqual([180, 60, 0, 255]);
    expect(read(50, 50)).toEqual([0, 240, 0, 255]);
  });
  it("incorporates depth changes when mapping stops to the path", () => {
    const guide = new SurfaceGuide(100, 100, 4, new Matrix4(), (ray) => ({ point: ray.at(1, ray.origin.clone()) }));
    guide.extend(
      [
        { point: [-0.8, 0, 0], faceId: 0 },
        { point: [0, 0, 0], faceId: 1 },
        { point: [0, 0, 0.8], faceId: 2 },
      ],
      0.2,
      50,
      Infinity
    );
    const i = (12 * guide.cols + 12) * 4;
    const out = guide.rasterize([
      [255, 0, 0, 255],
      [0, 255, 0, 255],
      [0, 0, 255, 255],
    ]);
    expect([...out.slice(i, i + 4)]).toEqual([0, 255, 0, 255]);
  });
});

it.each([65, 76, 80])("keeps the projected radius on a continuous %i degree slope", (degrees) => {
  const width = 1486,
    height = 968,
    px = 6,
    radius = 9.5;
  const angle = (degrees * Math.PI) / 180;
  const tree = new MeshBVH(new PlaneGeometry(45, 45, 80, 80).rotateY(angle));
  const step = (2 * px * radius) / 30;
  const clip = new Matrix4().makeScale((2 * px) / width, (2 * px) / height, 0.01);
  const guide = new SurfaceGuide(
    width,
    height,
    step,
    clip,
    (ray) => tree.raycastFirst(ray, DoubleSide) ?? undefined
  );
  const points = [-7, 7].map((y) => ({ faceId: 0, point: [0, y, 0] as [number, number, number] }));
  guide.extend(points, radius, px, Infinity);
  let covered = 0;
  for (let x = 0; x < width; x++) if (guide.coverage(x, height / 2) >= 128) covered++;
  expect(Math.abs(covered - 2 * px * radius * Math.cos(angle))).toBeLessThan(step + 1);
});

it.each([null, 3])("marks only the real wire contact with a backing plane at %s mm", (back) => {
  const tree = new MeshBVH(new PlaneGeometry(0.2, 8));
  const panel = back == null ? null : new MeshBVH(new PlaneGeometry(8, 8).translate(0, 0, back));
  const guide = new SurfaceGuide(
    100,
    100,
    2,
    new Matrix4().makeScale(0.1, 0.1, 0.05),
    (ray) => tree.raycastFirst(ray, DoubleSide) ?? panel?.raycastFirst(ray, DoubleSide) ?? undefined
  );
  guide.extend([{ faceId: 0, point: [0, 0, 0] }], 2, 5, Infinity);
  const pixels = guide.rasterize([
    [230, 0, 0, 255],
    [0, 255, 0, 255],
  ]);
  const marked = Array.from(pixels).filter((val, i) => i % 4 === 3 && val > 0);
  expect(marked).toHaveLength(1);
  expect(pixels[4 * (25 * guide.cols + 25)]).toBe(230);
});
