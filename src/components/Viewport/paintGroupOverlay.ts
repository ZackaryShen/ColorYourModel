import { BufferAttribute, Color, type BufferGeometry, type Material } from "three";

const tint = new Color(0x1769ba);
const stripe = new Color(0xfff6dd);

/** Mark each selected face's three vertices without touching model colors. */
export function writePaintGroupMask(geometry: BufferGeometry, labels: ArrayLike<number>, members: number[]): boolean {
  const vertexCount = labels.length * 3;
  if (!members.length || vertexCount !== geometry.getAttribute("position")?.count) return false;

  let attribute = geometry.getAttribute("aPaintGroup");
  if (!attribute || attribute.count !== vertexCount) {
    attribute = new BufferAttribute(new Uint8Array(vertexCount), 1);
    geometry.setAttribute("aPaintGroup", attribute);
  }
  const selected = new Set(members);
  const values = attribute.array;
  for (let face = 0; face < labels.length; face++) {
    const value = selected.has(labels[face]) ? 1 : 0;
    const start = face * 3;
    values[start] = values[start + 1] = values[start + 2] = value;
  }
  attribute.needsUpdate = true;
  return true;
}

type MaterialShader = Parameters<Material["onBeforeCompile"]>[0];

/** Draw the hatch on the model itself using the existing depth test. */
export function patchPaintGroupShader(shader: MaterialShader, active: { value: number }) {
  shader.uniforms.uPaintGroupActive = active;
  shader.uniforms.uPaintGroupTint = { value: tint };
  shader.uniforms.uPaintGroupStripe = { value: stripe };
  shader.vertexShader = shader.vertexShader
    .replace("#include <common>", "#include <common>\nattribute float aPaintGroup;\nflat varying float vPaintGroup;")
    .replace("#include <begin_vertex>", "#include <begin_vertex>\nvPaintGroup = aPaintGroup;");
  shader.fragmentShader = shader.fragmentShader
    .replace("#include <common>", `#include <common>
uniform float uPaintGroupActive;
uniform vec3 uPaintGroupTint;
uniform vec3 uPaintGroupStripe;
flat varying float vPaintGroup;`)
    .replace("#include <opaque_fragment>", `
if (uPaintGroupActive > 0.5 && vPaintGroup > 0.5) {
  float diagonal = mod(gl_FragCoord.x + gl_FragCoord.y, 16.0);
  float hatch = smoothstep(0.0, 1.0, diagonal) * (1.0 - smoothstep(4.0, 5.0, diagonal));
  vec3 ink = mix(uPaintGroupTint, uPaintGroupStripe, hatch);
  outgoingLight = mix(outgoingLight, ink, mix(0.55, 0.86, hatch));
}
#include <opaque_fragment>`);
}
