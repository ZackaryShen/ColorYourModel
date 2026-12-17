import { expect, it } from "vitest";
import type { GeometryClass } from "./geometryClasses";
import { correctTail } from "./motorcycleTail";

function fixture() {
  const mesh = { vertices: [] as number[], faces: [] as number[] };
  function patch(x: number, z: number, dx: number, dz = 0, reverse = false) {
    const i = mesh.vertices.length / 3;
    mesh.vertices.push(x, -1, z, x + dx, -1, z + dz, x, 1, z, x + dx, 1, z + dz);
    const triangles = [i, i + 1, i + 2, i + 2, i + 1, i + 3];
    const j = mesh.faces.length / 3;
    mesh.faces.push(...(reverse ? triangles.reverse() : triangles));
    return [j, j + 1];
  }
  const wheels = [0, 10].map((x) => ({ tread: patch(x - 1, 0, 2) }));
  const fits = ["saddle", "silencer"].flatMap((key) =>
    [0, 1].map((i) => ({
      id: "body:" + key + ":" + i,
      fitted: true,
      faceIndices: key === "saddle" ? patch(4, 5, 4) : patch(9, 3, 2),
    })),
  );
  const top = patch(8.5, 6, 4);
  const shell = [...top, ...patch(8.5, 4, 4, 0, true), ...patch(12.5, 6, 0, -2)];
  function group(faceIndices: number[], name = "后座垫"): GeometryClass {
    return {
      members: [{ id: "test", source: null, name: "panel", faceIndices }],
      name,
      numbers: [1],
      evidence: { image: 1, point: [0.6, 0.5] },
    };
  }
  return { mesh, wheels, fits, top, shell, group };
}

it("corrects a seat label only for a wraparound shell behind the saddle and over the exhaust", () => {
  const { mesh, wheels, fits, shell, group } = fixture();
  expect(correctTail(mesh, wheels, fits, group(shell), true)).toMatchObject({
    name: "尾壳",
    originalName: "后座垫",
  });
  expect(correctTail(mesh, wheels.reverse(), fits, group(shell, "Pillion seat"), false)).toMatchObject({
    name: "Tail cowl",
    originalName: "Pillion seat",
  });
});
it("preserves an actual rear pad, conflicting observations, incomplete fits and unrelated names", () => {
  const { mesh, wheels, fits, top, shell, group } = fixture();
  for (const g of [
    group(top),
    group(shell, "尾灯"),
    { ...group(shell), other: { ...group(shell).evidence, name: "座架" } },
  ])
    expect(correctTail(mesh, wheels, fits, g, true)).toBe(g);
  const seat = group(shell);
  expect(correctTail(mesh, wheels, fits.slice(0, 3), seat, true)).toBe(seat);
});
