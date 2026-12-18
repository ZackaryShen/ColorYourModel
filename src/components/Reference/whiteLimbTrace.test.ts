import { Matrix4, Vector3 } from "three";
import { expect, it } from "vitest";
import type { Branch } from "./whiteSkeleton";
import { traceLimbExtensions } from "./whiteLimbTrace";

function fixture(gap: "none" | "open" | "pinch" | "fold" = "none") {
  const vertices: number[] = [], faces: number[] = [];
  const groups = ["near", "tip", "mixed"].map(name => ({
    id: `geometry:0:8000:${name}:pending`, name, faceIndices: [] as number[], source: null,
  }));
  const [near, tip, mixed] = groups;
  const count = 36, pitch = .25, low = -2, high = 10;
  const shells = new Map<number, number>();
  for (let i = Math.round(low / pitch); i <= Math.round(high / pitch); i++) {
    const x = i * pitch;
    const bow = .07 * Math.max(0, x - 1) ** 1.5;
    const radius = 1 + Math.max(0, x - 6.75) * 2.2;
    shells.set(i, vertices.length/3);
    for (let j = 0; j < count; j++) {
      const theta = 2 * Math.PI * j / count;
      vertices.push(x, bow + radius * Math.cos(theta), radius * Math.sin(theta));
    }
  }
  const join = (group: typeof near, a: number, b: number, c: number) => {
    group.faceIndices.push(faces.length / 3);
    faces.push(a, b, c);
  };
  for (let i = Math.round(low / pitch); i < Math.round(high / pitch); i++) {
    const owner = i < 0 ? tip : i < 12 ? near : mixed;
    const from = shells.get(i)!, to = shells.get(i+1)!;
    for (let j = 0; j < count; j++) {
      const next = (j+1) % count;
      if (i >= 11 && i < 15 && gap !== "none") {
        // A near-coincident shell or a point contact has no second path.
        if (gap === "pinch" && i === 11 && j === 0) {
          join(mixed, from, shells.get(15)!, shells.get(15)! + 1);
        }
        if (gap !== "fold" || ![0, 1, 17, 18].includes(j)) continue;
      }
      join(owner, from+j, to+j, to+next);
      join(owner, from+j, to+next, from+next);
    }
  }
  const joint = { proximal: near.id, distal: tip.id, center: [0,0,0], axis: [-1,0,0], radius: 1, bendDegrees: 0 };
  const branches: Branch[] = [{target: tip.id, joint}];
  return {mesh: {vertices,faces}, groups, branches, joint, mixed};
}

it("extracts the witnessed tube from a parent that widens into another surface", () => {
  const {mesh,groups,branches,mixed} = fixture();
  const [extension] = traceLimbExtensions(mesh, groups, branches);
  const [segment] = extension.segments;
  expect(segment.parent).toBe(mixed.id);
  expect(segment.sections.length).toBeGreaterThanOrEqual(4);
  expect(segment.faceIndices).toContain(segment.seedFace);
  expect([...segment.faceIndices].every(face => mixed.faceIndices.includes(face))).toBe(true);
  expect(segment.faceIndices.length).toBeLessThan(mixed.faceIndices.length / 2);
  expect(segment.sections.at(-1)!.center[0]).toBeLessThan(8);
  expect(segment.sections.every((s,i,all) => i === 0 || s.center[0] > all[i-1].center[0])).toBe(true);
});

it("tracks the same original faces after rotating and translating the mesh", () => {
  const {mesh,groups,branches,joint} = fixture();
  const [before] = traceLimbExtensions(mesh, groups, branches);
  const matrix = new Matrix4().makeRotationAxis(new Vector3(2,-1,3).normalize(), 1.6).setPosition(7,10,3);
  const p = new Vector3();
  for (let i = 0; i < mesh.vertices.length; i += 3) p.fromArray(mesh.vertices,i).applyMatrix4(matrix).toArray(mesh.vertices,i);
  joint.center = p.fromArray(joint.center).applyMatrix4(matrix).toArray();
  joint.axis = p.fromArray(joint.axis).transformDirection(matrix).toArray();
  const [after] = traceLimbExtensions(mesh, groups, branches);
  expect(after.segments[0].faceIndices).toEqual(before.segments[0].faceIndices);
  expect(after.segments[0].sections[0].radius).toBeCloseTo(before.segments[0].sections[0].radius, 10);
});

it.each(["open", "pinch"] as const)("rejects a coaxial continuation with %s topology", gap => {
  const {mesh,groups,branches} = fixture(gap);
  expect(traceLimbExtensions(mesh, groups, branches)).toEqual([]);
});

it("recovers a section past an open cuff when two indexed strip paths remain", () => {
  const {mesh,groups,branches,mixed} = fixture("fold");
  const segment = traceLimbExtensions(mesh, groups, branches)[0]?.segments[0];
  expect(segment?.parent).toBe(mixed.id);
  expect(segment?.entryGap?.before.center[0]).toBeLessThan(2.8);
  expect(segment?.sections[0].center[0]).toBeGreaterThan(3.75);
});

it("respects excluded geometry and authored part boundaries", () => {
  const {mesh,groups,branches,mixed} = fixture();
  expect(traceLimbExtensions(mesh, groups, branches, [mixed.id])).toEqual([]);
  mixed.id = "geometry:8000:9000:mixed:pending";
  expect(traceLimbExtensions(mesh, groups, branches)).toEqual([]);
});
