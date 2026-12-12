import { Vector3 } from "three";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import { bandFramePoint, type BandFrame, type BandMesh, type Point } from "./band";
import type { LocalGeometryPreview, LocalVertexMove } from "./localGeometry";
import { connectedSurface } from "./referenceGeometry";

export interface RimEdit {
  depth: number;
  heightDelta: number;
  thicknessDelta: number;
}

export async function editCircularRim(
  mesh: BandMesh,
  frame: BandFrame,
  edit: RimEdit,
  hidden: Set<number>,
  render: (source: string) => Promise<string>,
): Promise<LocalGeometryPreview> {
  const { depth, heightDelta, thicknessDelta } = edit;
  if (
    ![depth, heightDelta, thicknessDelta].every(Number.isFinite) ||
    depth <= 0 || depth > frame.radius ||
    Math.abs(heightDelta) >= depth / 2 ||
    (heightDelta === 0 && thicknessDelta === 0)
  ) {
    throw Error("Use a positive edit depth and a height change below half that depth.");
  }

  // Keep the cut plane fixed. Lowering the lip still leaves enough room for
  // the transition and all incident faces of the changed vertices.
  const supportDepth = depth + Math.max(0, -heightDelta);
  const local = new Float32Array(mesh.vertices.length);
  const point = new Vector3();
  for (let i = 0; i < local.length; i += 3) {
    bandFramePoint(frame, point.fromArray(mesh.vertices, i)).toArray(local, i);
  }
  const planeTolerance = Math.max(0.02, frame.radius * 0.001);
  const radius = (i: number) => Math.hypot(local[i], local[i + 1]);
  const candidates: number[] = [];
  let seed: number | null = null;
  for (let f = 0; f < mesh.faces.length / 3; f++) {
    const i = 3 * mesh.faces[3 * f];
    const j = 3 * mesh.faces[3 * f + 1];
    const k = 3 * mesh.faces[3 * f + 2];
    if (Math.max(local[i + 2], local[j + 2], local[k + 2]) <= -supportDepth) continue;
    if (Math.min(radius(i), radius(j), radius(k)) < frame.radius * 0.65 ||
        Math.max(radius(i), radius(j), radius(k)) > frame.radius * 1.15) continue;
    if ([i, j, k].every((v) => Math.abs(local[v + 2]) <= planeTolerance)) seed ??= f;
    candidates.push(f);
  }
  if (seed === null) throw Error("Pick three points on the flat top of the circular lip.");
  const ringFaces = connectedSurface(mesh, candidates, seed);
  const ringVertices = new Set<number>();
  for (const face of ringFaces) {
    for (let j = 0; j < 3; j++) ringVertices.add(mesh.faces[3 * face + j]);
  }

  // The clicks identify the top plane. The annular surface itself gives a
  // centre even when the three clicks are at different depths across the lip.
  let areaSum = 0, sumX = 0, sumY = 0;
  for (const face of ringFaces) {
    const a = 3 * mesh.faces[3 * face];
    const b = 3 * mesh.faces[3 * face + 1];
    const c = 3 * mesh.faces[3 * face + 2];
    if ([a, b, c].some((i) => Math.abs(local[i + 2]) > planeTolerance)) continue;
    const area = Math.abs((local[b] - local[a]) * (local[c + 1] - local[a + 1]) -
      (local[c] - local[a]) * (local[b + 1] - local[a + 1]));
    areaSum += area;
    sumX += (local[a] + local[b] + local[c]) * area;
    sumY += (local[a + 1] + local[b + 1] + local[c + 1]) * area;
  }
  if (areaSum <= 0) throw Error("The rim plane has no measurable surface.");
  const offsetX = sumX / (3 * areaSum), offsetY = sumY / (3 * areaSum);
  const center = frame.center.clone().addScaledVector(frame.x, offsetX).addScaledVector(frame.y, offsetY);
  for (const vertex of ringVertices) {
    local[3 * vertex] -= offsetX;
    local[3 * vertex + 1] -= offsetY;
  }

  let originalInner = Infinity, originalOuter = 0;
  for (const vertex of ringVertices) {
    const offset = 3 * vertex;
    const z = local[offset + 2];
    if (z > planeTolerance) throw Error("The lip has geometry above the fitted plane.");
    if (z < -planeTolerance) continue;
    originalInner = Math.min(originalInner, radius(offset));
    originalOuter = Math.max(originalOuter, radius(offset));
  }
  const nominalThickness = originalOuter - originalInner;
  const targetInner = originalInner - thicknessDelta;
  if (
    nominalThickness < 2 * planeTolerance ||
    Math.abs(originalOuter - frame.radius) > nominalThickness + 3 * planeTolerance ||
    targetInner < 0.65 * originalOuter ||
    originalOuter - targetInner < 2 * planeTolerance
  ) {
    throw Error("The ring must have separate circular walls and a positive wall thickness.");
  }
  const innerSectors = new Set<number>(), outerSectors = new Set<number>();
  for (const vertex of ringVertices) {
    const offset = 3 * vertex;
    if (local[offset + 2] < -planeTolerance) continue;
    const theta = Math.atan2(local[offset + 1], local[offset]);
    const sector = Math.min(15, Math.floor((theta + Math.PI) / (2 * Math.PI) * 16));
    if (Math.abs(radius(offset) - originalInner) <= planeTolerance) innerSectors.add(sector);
    if (Math.abs(radius(offset) - originalOuter) <= planeTolerance) outerSectors.add(sector);
  }
  if (innerSectors.size < 14 || outerSectors.size < 14) {
    throw Error("Both circular walls must support the full lip.");
  }

  // OpenSCAD supplies the new top plane and inner radius. Preserve the imported
  // tessellation by fitting its vertices to that profile and blending to zero
  // at the base of the edit, so adjacent unedited triangles keep their edges.
  const profile = await render(`$fn=96;
rotate_extrude() polygon([
  [${originalOuter},${-supportDepth}],
  [${originalOuter},${heightDelta}],
  [${targetInner},${heightDelta}],
  [${originalInner},${-supportDepth}]
]);`);
  const solid = new STLLoader().parse(new TextEncoder().encode(profile).buffer);
  const positions = solid.getAttribute("position");
  try {
    solid.computeBoundingBox();
    const newTop = solid.boundingBox!.max.z;
    let newInner = Infinity;
    for (let i = 0; i < positions.count; i++) {
      if (Math.abs(positions.getZ(i) - newTop) < 1e-4) {
        newInner = Math.min(newInner, Math.hypot(positions.getX(i), positions.getY(i)));
      }
    }
    if (
      !Number.isFinite(newTop) || !Number.isFinite(newInner) ||
      Math.abs(newTop - heightDelta) > planeTolerance ||
      Math.abs(newInner - targetInner) > planeTolerance
    ) {
      throw Error("OpenSCAD did not generate the requested circular profile.");
    }

    const vertices = Float32Array.from(mesh.vertices);
    const changed = new Set<number>();
    const moves: LocalVertexMove[] = [];
    for (const vertex of ringVertices) {
      const offset = vertex * 3;
      const [x, y, z] = local.subarray(offset, offset + 3);
      if (z <= -supportDepth) continue;
      const weight = z >= -planeTolerance ? 1 : 1 + z / supportDepth;
      const r = radius(offset);
      // Taper is retained. The transition between the walls keeps intermediate
      // samples of the top surface from moving past either boundary.
      const inside = Math.max(0, Math.min(1, (originalOuter - r) / nominalThickness));
      const newRadius = r + (newInner - originalInner) * weight * inside;
      const scale = newRadius / r;
      const newZ = z + newTop * weight;
      if (scale === 1 && newZ === z) continue;
      point.copy(center)
        .addScaledVector(frame.x, x * scale)
        .addScaledVector(frame.y, y * scale)
        .addScaledVector(frame.z, newZ)
        .toArray(vertices, offset);
      local[offset + 2] = newZ;
      const position: Point = [vertices[offset], vertices[offset + 1], vertices[offset + 2]];
      if (position.some((value, j) => value !== mesh.vertices[offset + j])) {
        changed.add(vertex);
        moves.push({ vertex, position });
      }
    }
    const ring = new Set(ringFaces);
    const faceIndices: number[] = [];
    for (let f = 0; f < mesh.faces.length / 3; f++) {
      const a = mesh.faces[3 * f], b = mesh.faces[3 * f + 1], c = mesh.faces[3 * f + 2];
      const moved = changed.has(a) || changed.has(b) || changed.has(c);
      if (moved && (!ring.has(f) || hidden.has(mesh.segmentLabels[f]))) {
        throw Error("The lip is attached to a hidden face or geometry outside the profile.");
      }
      if (!ring.has(f)) continue;
      const meanZ = (local[3 * a + 2] + local[3 * b + 2] + local[3 * c + 2]) / 3;
      if (meanZ >= newTop - depth && !hidden.has(mesh.segmentLabels[f])) faceIndices.push(f);
    }
    if (!changed.size || !faceIndices.length) throw Error("No editable lip was found.");
    return { vertices, faceIndices, moves };
  } finally {
    solid.dispose();
  }
}
