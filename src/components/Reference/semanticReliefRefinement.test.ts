import { describe, expect, it } from "vitest";
import { refineSemanticReliefSlot } from "./semanticReliefRefinement";

const mesh = {
  vertices: [
    0, 0, 0, 2, 0, 0, 0, 2, 0, // Slot floor
    0, -1, .3, 2, 2, -.8, -1, 0, .3, // Inner bevel, convex edge and protected neighboring face
    -1, -1, .3, 0, -2, .5,
  ],
  faces: [
    0, 1, 2,
    1, 0, 3,
    2, 1, 4,
    0, 2, 5,
    0, 3, 6,
  ],
};

describe("refineSemanticReliefSlot", () => {
  it("adds one editable fine first-hit bevel while excluding protected, convex and second-ring faces", async () => {
    const result = await refineSemanticReliefSlot(mesh, [0, 1, 2, 4], [0], Int32Array.of(-1, 0, 1, 2, 3, 4), {
      towardCamera: [0, 0, 1],
    });
    expect(result).toEqual([0, 1]);
  });

  it("preserves the seed when its neighbor misses the fine view or the seed itself has no fine hit", async () => {
    expect(await refineSemanticReliefSlot(mesh, [0, 1], [0], Int32Array.of(-1, 0))).toEqual([0]);
    expect(await refineSemanticReliefSlot(mesh, [0, 1], [0], Int32Array.of(-1, 1))).toEqual([0]);
  });

  it("counts protected incident faces before crossing a manifold shared edge", async () => {
    const nonManifold = { ...mesh, faces: [...mesh.faces, 1, 0, 7] };
    expect(await refineSemanticReliefSlot(nonManifold, [0, 1], [0], Uint32Array.of(0xffffffff, 0, 1))).toEqual([0]);
  });

  it("keeps the convex lip excluded when the same mesh has reversed winding", async () => {
    const reversed = [...mesh.faces];
    for (let i = 0; i < reversed.length; i += 3) [reversed[i + 1], reversed[i + 2]] = [reversed[i + 2], reversed[i + 1]];
    expect(await refineSemanticReliefSlot({ ...mesh, faces: reversed }, [0, 1, 2], [0], Int32Array.of(0, 1, 2), {
      towardCamera: [0, 0, 1],
    })).toEqual([0, 1]);
  });

  it("ignores invalid or protected seed indices and accepts cancellation", async () => {
    const hits = Int32Array.of(0, 1, 3);
    expect(await refineSemanticReliefSlot(mesh, [0, 1], [0, 0, -1, 3, 6], hits)).toEqual([0, 1]);
    await expect(refineSemanticReliefSlot(mesh, [0, 1], [0], hits, { active: () => false }))
      .rejects.toMatchObject({ name: "AbortError" });
  });
});
