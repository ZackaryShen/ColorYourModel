import { BufferGeometry, Float32BufferAttribute, ShaderLib, Uint8BufferAttribute } from "three";
import { describe, expect, it } from "vitest";
import { patchPaintGroupShader, writePaintGroupMask } from "./paintGroupOverlay";

describe("paint group viewport overlay", () => {
  it("marks all faces of two separate closed shells without changing face colors or hidden flags", () => {
    const geometry = new BufferGeometry();
    const tetrahedron = [0, 1, 2, 0, 1, 3, 1, 2, 3, 0, 2, 3];
    const vertices = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]];
    const positions = [0, 10, 20].flatMap(offset => tetrahedron.flatMap(index => {
      const [x, y, z] = vertices[index];
      return [x + offset, y, z];
    }));
    geometry.setAttribute("position", new Float32BufferAttribute(positions, 3));
    geometry.setAttribute("color", new Float32BufferAttribute(positions.map(() => 0.5), 3));
    const hidden = new Uint8Array(positions.length / 3);
    hidden.fill(1, 12, 24);
    geometry.setAttribute("aHidden", new Uint8BufferAttribute(hidden, 1));

    const labels = [1, 1, 1, 1, 5, 5, 5, 5, 9, 9, 9, 9];
    expect(writePaintGroupMask(geometry, labels, [])).toBe(false);
    expect(geometry.getAttribute("aPaintGroup")).toBeUndefined();
    expect(writePaintGroupMask(geometry, labels, [1, 5])).toBe(true);
    const mask = geometry.getAttribute("aPaintGroup");
    expect(Array.from(mask.array)).toEqual([...Array(24).fill(1), ...Array(12).fill(0)]);
    expect(Array.from(geometry.getAttribute("color").array)).toEqual(positions.map(() => 0.5));
    expect(Array.from(geometry.getAttribute("aHidden").array)).toEqual([
      ...Array(12).fill(0), ...Array(12).fill(1), ...Array(12).fill(0),
    ]);

    expect(writePaintGroupMask(geometry, labels, [9])).toBe(true);
    expect(geometry.getAttribute("aPaintGroup")).toBe(mask);
    expect(Array.from(mask.array)).toEqual([...Array(24).fill(0), ...Array(12).fill(1)]);
    expect(writePaintGroupMask(geometry, labels.slice(0, 4), [1])).toBe(false);
  });

  it.each(["basic", "lambert"] as const)("applies the %s hatch after shading and the hidden-face discard", material => {
    const base = ShaderLib[material];
    const shader = {
      uniforms: {},
      vertexShader: base.vertexShader,
      fragmentShader: base.fragmentShader.replace("#include <color_fragment>", "#include <color_fragment>\nif (vHidden > 0.5) discard;"),
    };
    const active = { value: 0 };
    patchPaintGroupShader(shader, active);
    expect(shader.uniforms).toMatchObject({ uPaintGroupActive: active });
    expect(shader.vertexShader).toContain("vPaintGroup = aPaintGroup;");
    const deny = shader.fragmentShader.indexOf("if (vHidden > 0.5) discard;");
    const gate = shader.fragmentShader.indexOf("if (uPaintGroupActive > 0.5 && vPaintGroup > 0.5)");
    const color = shader.fragmentShader.indexOf("outgoingLight = mix(outgoingLight, ink");
    const opaque = shader.fragmentShader.indexOf("#include <opaque_fragment>");
    expect(deny).toBeGreaterThan(0);
    expect(gate).toBeGreaterThan(deny);
    expect(color).toBeGreaterThan(gate);
    expect(opaque).toBeGreaterThan(color);
    expect(shader.fragmentShader).toContain("gl_FragCoord.x + gl_FragCoord.y");
  });
});
