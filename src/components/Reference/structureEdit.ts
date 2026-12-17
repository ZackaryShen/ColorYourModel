import { Vector3 } from "three";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import type { BandMesh, Point } from "./band";
import type { LocalGeometryPreview, LocalVertexMove } from "./localGeometry";
import { bounds, structureGroups } from "./structure";

export type StructureEdit = {
  mode: "piece";
  face: number;
  axis: 0 | 1 | 2;
  delta: number;
};

function fade(t: number) {
  const x = Math.max(0, Math.min(1, t * 2));
  return x * x * (3 - 2 * x);
}

// Measure a plate-aligned OpenSCAD envelope. Only deform the chosen piece,
// keeping the interface of a cap or base fixed and the print bed stationary.
export async function editStructure(
  mesh: BandMesh,
  edit: StructureEdit,
  hidden: Set<number>,
  render: (source: string) => Promise<string>,
): Promise<LocalGeometryPreview> {
  const { face, axis, delta } = edit;
  const group = (await structureGroups(mesh, true)).find((g) =>
    g.faceIndices.includes(face),
  );
  if (!group || group.kind === "body")
    throw Error("Pick a separate piece, top assembly or round base.");
  const { faceIndices, kind } = group;
  const { min, size } = bounds(mesh, faceIndices);
  if (
    !size.every((v) => v > 0 && Number.isFinite(v)) ||
    ![0, 1, 2].includes(axis) ||
    !Number.isFinite(delta) ||
    Math.abs(delta) < 0.01 ||
    Math.abs(delta) > Math.min(2, size[axis] * 0.05)
  )
    throw Error("Use a change of 0.01–2 mm, up to 5% of the dimension.");
  if (kind === "plinth" && axis === 2)
    throw Error("The base sits on the bed. Change its width or depth instead.");
  const picked = new Uint8Array(mesh.faces.length / 3);
  for (const i of faceIndices) {
    if (hidden.has(mesh.segmentLabels[i]))
      throw Error("A face of the part is hidden.");
    picked[i] = 1;
  }
  const vertices = Float32Array.from(mesh.vertices);
  const ids = new Uint8Array(vertices.length / 3);
  for (let i = 0; i < mesh.faces.length; i++)
    ids[mesh.faces[i]] |= picked[Math.floor(i / 3)] ? 1 : 2;
  const target = size.slice();
  target[axis] += delta;
  const stl = await render("cube([" + target.join(",") + "]);");
  const solid = new STLLoader().parse(new TextEncoder().encode(stl).buffer);
  solid.computeBoundingBox();
  const scale =
    solid.boundingBox!.getSize(new Vector3()).getComponent(axis) / size[axis];
  solid.dispose();
  if (
    !Number.isFinite(scale) ||
    Math.abs((scale - 1) * size[axis] - delta) > 0.005
  )
    throw Error("Template dimensions disagree.");
  let origin = min[axis] + (axis === 2 ? 0 : size[axis] / 2);
  // If one extremum sits on a fixed seam, take up the full change
  // at the free end, rather than losing half of the requested change.
  let low = Infinity,
    high = -Infinity;
  if (kind === "cap" && axis !== 2) {
    for (let v = 0; v < ids.length; v++)
      if (ids[v] === 3) {
        const value = vertices[3 * v + axis];
        low = Math.min(low, value);
        high = Math.max(high, value);
      }
    if (low <= min[axis] + Math.abs(delta)) origin = min[axis];
    else if (high >= min[axis] + size[axis] - Math.abs(delta))
      origin = min[axis] + size[axis];
  }
  const moves: LocalVertexMove[] = [];
  for (let v = 0; v < ids.length; v++) {
    if (ids[v] !== 1) continue;
    const i = v * 3;
    // Fade to zero in the half adjacent to the fixed surface.
    const z = (vertices[i + 2] - min[2]) / size[2];
    // Overhangs outside the joint can move even near the joint's height.
    const lateral = Number.isFinite(low)
      ? Math.max(low - vertices[i + axis], vertices[i + axis] - high, 0) /
        (size[axis] * 0.5)
      : 0;
    // Smoothly blend both directions. A hard max can turn a thin triangle
    // inside out where the height and overhang influences cross.
    const w =
      kind === "plinth"
        ? fade(1 - z)
        : kind === "cap"
          ? 1 - (1 - fade(z)) * (1 - fade(lateral))
          : 1;
    vertices[i + axis] += (vertices[i + axis] - origin) * (scale - 1) * w;
    if (vertices[i + axis] !== Math.fround(mesh.vertices[i + axis]))
      moves.push({
        vertex: v,
        position: [vertices[i], vertices[i + 1], vertices[i + 2]] as Point,
      });
  }
  const result = bounds({ vertices, faces: mesh.faces }, faceIndices);
  if (
    !moves.length ||
    Math.abs(result.size[axis] - target[axis]) >
      Math.max(0.01, Math.abs(delta) * 0.1)
  )
    throw Error("Fixed seams prevent this dimension change.");
  if (kind === "piece") {
    // Do not expand into another print. Reject even possible contact.
    for (let i = 0; i < ids.length; i++) {
      if (ids[i] === 3) throw Error("Part shares vertices.");
    }
    if (delta > 0)
      for (let f = 0; f < picked.length; f++) {
        if (picked[f]) continue;
        let contact = true;
        for (let k = 0; k < 3; k++) {
          const a = vertices[mesh.faces[3 * f] * 3 + k],
            b = vertices[mesh.faces[3 * f + 1] * 3 + k],
            c = vertices[mesh.faces[3 * f + 2] * 3 + k];
          if (
            Math.min(a, b, c) > result.max[k] ||
            Math.max(a, b, c) < result.min[k]
          ) {
            contact = false;
            break;
          }
        }
        if (contact) throw Error("Check clearance to the neighboring piece.");
      }
  }
  return { vertices, faceIndices, moves };
}
