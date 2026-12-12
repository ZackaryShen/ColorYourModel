import { Ray, Vector3 } from "three";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import type { BandMesh, Point } from "./band";
import { connectedSurface } from "./referenceGeometry";
import type { LocalGeometryPreview, LocalVertexMove } from "./localGeometry";

export interface RecessPick {
  face: number;
  position: Point;
}

export interface RecessEdit {
  widthDelta: number;
  depthDelta: number;
}

const clamp = (value: number) => Math.min(1, Math.max(0, value));

function smooth(value: number) {
  const t = clamp(value);
  return t * t * (3 - 2 * t);
}

function readCorner(mesh: BandMesh, index: number, out: Vector3) {
  return out.fromArray(mesh.vertices, 3 * mesh.faces[index]);
}

function nearbyHit(mesh: BandMesh, at: Vector3, toward: Vector3) {
  const ray = new Ray(at, toward);
  const a = new Vector3(), b = new Vector3(), c = new Vector3(), point = new Vector3();
  let face = -1, distance = Infinity;
  for (let i = 0; i < mesh.faces.length; i += 3) {
    readCorner(mesh, i, a);
    readCorner(mesh, i + 1, b);
    readCorner(mesh, i + 2, c);
    if (!ray.intersectTriangle(a, b, c, false, point)) continue;
    const d = point.distanceTo(at);
    if (d < distance) {
      distance = d;
      face = i / 3;
    }
  }
  return { face, distance };
}

function preserveThinTriangles(
  mesh: BandMesh, updated: Float32Array, attached: Set<number>, moved: Set<number>,
) {
  const original = [new Vector3(), new Vector3(), new Vector3()];
  const edited = [new Vector3(), new Vector3(), new Vector3()];
  const edge = new Vector3(), offset = new Vector3();
  const before = new Vector3(), after = new Vector3();
  const a = new Vector3(), b = new Vector3();
  // A narrow bevel can contain vertices effectively on an edge. Interpolate
  // their displacement along that edge instead of bending a triangle off it.
  for (const face of attached) {
    const ids = [mesh.faces[3 * face], mesh.faces[3 * face + 1], mesh.faces[3 * face + 2]];
    for (let i = 0; i < 3; i++) {
      original[i].fromArray(mesh.vertices, 3 * ids[i]);
      edited[i].fromArray(updated, 3 * ids[i]);
    }
    const edgeLengths = original.map((p, i) => p.distanceToSquared(original[(i + 1) % 3]));
    const start = edgeLengths.indexOf(Math.max(...edgeLengths));
    const end = (start + 1) % 3, middle = (start + 2) % 3;
    const length = Math.sqrt(edgeLengths[start]);
    if (length === 0) continue;
    edge.subVectors(original[end], original[start]);
    offset.subVectors(original[middle], original[start]);
    before.crossVectors(edge, offset);
    after.subVectors(edited[end], edited[start]).cross(a.subVectors(edited[middle], edited[start]));
    if (before.dot(after) > 1e-4 * before.lengthSq()) continue;
    if (before.length() / length > 0.002 || !moved.has(ids[middle])) {
      throw Error("The slot edit would fold an original mesh face.");
    }
    const along = clamp(offset.dot(edge) / edgeLengths[start]);
    a.subVectors(edited[start], original[start]);
    b.subVectors(edited[end], original[end]);
    a.lerp(b, along).add(original[middle]).toArray(updated, 3 * ids[middle]);
  }
}

export async function editRecess(
  mesh: BandMesh,
  picks: RecessPick[],
  edit: RecessEdit,
  hidden: Set<number>,
  render: (source: string) => Promise<string>,
): Promise<LocalGeometryPreview> {
  if (
    picks.length !== 4 || new Set(picks.map(({ face }) => face)).size !== 4 ||
    picks.some(({ face, position }) => !Number.isInteger(face) || face < 0 ||
      face >= mesh.faces.length / 3 || !position.every(Number.isFinite))
  ) {
    throw Error("Pick four distinct points on the slot surfaces.");
  }
  if (picks.some(({ face }) => hidden.has(mesh.segmentLabels[face]))) {
    throw Error("The slot includes a hidden wall.");
  }
  if (![edit.widthDelta, edit.depthDelta].every(Number.isFinite) ||
      (edit.widthDelta === 0 && edit.depthDelta === 0)) {
    throw Error("Enter a finite change for the slot width or depth.");
  }

  const a = new Vector3(), b = new Vector3(), c = new Vector3(), n = new Vector3(), edge = new Vector3();
  function normal(face: number) {
    readCorner(mesh, face * 3, a);
    readCorner(mesh, face * 3 + 1, b);
    readCorner(mesh, face * 3 + 2, c);
    return n.subVectors(b, a).cross(edge.subVectors(c, a)).normalize();
  }
  const [left, right, rear, front] = picks.map(({ position }) => new Vector3(...position));
  const [leftNormal, rightNormal, rearNormal] = picks.slice(0, 3).map(({ face }) => normal(face).clone());
  const across = new Vector3().subVectors(right, left);
  const y = rearNormal.clone();
  const x = leftNormal.clone().sub(rightNormal);
  x.addScaledVector(y, -x.dot(y)).normalize();
  if (leftNormal.dot(rightNormal) > -0.80 || leftNormal.dot(x) < 0.88 ||
      rightNormal.dot(x) > -0.88 || across.dot(x) < across.length() * 0.82) {
    throw Error("Pick opposing inner side walls and the back wall of the same slot.");
  }
  const z = new Vector3().crossVectors(x, y);
  const probe = left.clone().lerp(right, 0.5);
  const origin = probe.clone().addScaledVector(y, rear.clone().sub(probe).dot(y));
  const depth = front.clone().sub(origin).dot(y);
  const leftHit = nearbyHit(mesh, probe, x.clone().negate());
  const rightHit = nearbyHit(mesh, probe, x);
  const backProbe = origin.clone().addScaledVector(z, rear.clone().sub(origin).dot(z));
  backProbe.addScaledVector(y, probe.clone().sub(origin).dot(y));
  const rearHit = nearbyHit(mesh, backProbe, y.clone().negate());
  const width = leftHit.distance + rightHit.distance;
  if (!Number.isFinite(width) || width <= 0.5 || depth <= 0.5 ||
      probe.clone().sub(origin).dot(y) < depth * 0.1 ||
      probe.clone().sub(origin).dot(y) > depth * 0.9 ||
      Math.abs(front.clone().sub(origin).dot(x)) > width * 0.35 ||
      Math.abs(edit.widthDelta) > width * 0.15 ||
      Math.abs(edit.depthDelta) > Math.min(depth, width) * 0.12) {
    throw Error("The slot landmarks or dimension changes are outside the supported profile.");
  }

  const half = width / 2;
  origin.addScaledVector(x, (rightHit.distance - leftHit.distance) / 2);
  const local = new Float32Array(mesh.vertices.length);
  for (let i = 0; i < local.length; i += 3) {
    a.fromArray(mesh.vertices, i).sub(origin);
    local.set([a.dot(x), a.dot(y), a.dot(z)], i);
  }

  const pools: number[][] = [[], [], []];
  const wallNormals = [leftNormal, rightNormal, rearNormal];
  const wallPoints = [left, right, rear];
  for (let face = 0; face < mesh.faces.length / 3; face++) {
    const pa = 3 * mesh.faces[face * 3], pb = 3 * mesh.faces[face * 3 + 1], pc = 3 * mesh.faces[face * 3 + 2];
    const cx = (local[pa] + local[pb] + local[pc]) / 3;
    const cy = (local[pa + 1] + local[pb + 1] + local[pc + 1]) / 3;
    if (Math.abs(cx) > width * 1.1 || cy < -depth * 0.05 || cy > depth * 1.03) continue;
    normal(face);
    a.add(b).add(c).multiplyScalar(1 / 3);
    for (let wall = 0; wall < 3; wall++) {
      const distance = (a.x - wallPoints[wall].x) * wallNormals[wall].x +
        (a.y - wallPoints[wall].y) * wallNormals[wall].y +
        (a.z - wallPoints[wall].z) * wallNormals[wall].z;
      if (n.dot(wallNormals[wall]) > 0.88 && Math.abs(distance) < width * 0.055) {
        pools[wall].push(face);
      }
    }
  }
  const walls = pools.map((faces, wall) => connectedSurface(mesh, faces, picks[wall].face));
  if (![leftHit, rightHit, rearHit].every(({ face }, wall) => (
    pools[wall].includes(picks[wall].face) && walls[wall].includes(face)
  ))) {
    throw Error("No clear section joins both side walls and the back wall.");
  }
  const selected = new Set(walls.flat());
  if ([...selected].some((face) => hidden.has(mesh.segmentLabels[face]))) {
    throw Error("The slot includes a hidden wall.");
  }
  let bottom = Infinity, top = -Infinity;
  for (const face of selected) {
    for (let i = 0; i < 3; i++) {
      const height = local[3 * mesh.faces[face * 3 + i] + 2];
      bottom = Math.min(height, bottom);
      top = Math.max(height, top);
    }
  }
  if (top - bottom < 0.2) throw Error("The supported slot walls have no vertical extent.");

  // The target profile preserves the front datum; growing its depth moves the
  // back wall. A bounded displacement field joins it to the original solid.
  const source = `translate([-${(width + edit.widthDelta) / 2},-${edit.depthDelta},${bottom}])
cube([${width + edit.widthDelta},${depth + edit.depthDelta},${top - bottom}]);`;
  const solid = new STLLoader().parse(new TextEncoder().encode(await render(source)).buffer);
  let halfShift: number, backShift: number;
  try {
    solid.computeBoundingBox();
    const box = solid.boundingBox!;
    halfShift = (box.max.x - box.min.x - width) / 2;
    backShift = box.min.y;
    if (![halfShift, backShift].every(Number.isFinite) ||
        Math.abs(halfShift * 2 - edit.widthDelta) > 0.02 ||
        Math.abs(backShift + edit.depthDelta) > 0.02 ||
        Math.abs(box.max.y - depth) > 0.02) {
      throw Error("OpenSCAD did not return the requested slot profile.");
    }
  } finally {
    solid.dispose();
  }

  const vertices = Float32Array.from(mesh.vertices);
  const moved = new Set<number>();
  const moves: LocalVertexMove[] = [];
  for (let i = 0; i < vertices.length; i += 3) {
    const px = local[i], py = local[i + 1], pz = local[i + 2];
    const outer = smooth((half * 2.4 - Math.abs(px)) / (half * 1.3));
    const vertical = smooth(1 - Math.max(bottom - pz, pz - top, 0) / (width * 0.16));
    const towardBack = smooth(1 + py / (width * 0.24));
    const towardFront = smooth((depth - py) / (depth * 0.21));
    const weight = outer * vertical * towardBack * towardFront;
    if (weight === 0) continue;
    const dx = edit.widthDelta ? halfShift * weight * Math.max(-1, Math.min(1, px / (half * 0.88))) : 0;
    // A shallow transition at the slot's upper and lower seams keeps the
    // adjacent print surface from buckling when a long triangle spans the collar.
    const seamBlend = (top - bottom) * 0.17;
    const fromSeams = smooth((pz - bottom) / seamBlend) * smooth((top - pz) / seamBlend);
    const dy = edit.depthDelta
      ? backShift * weight * fromSeams * smooth((depth * 0.82 - py) / (depth * 0.68)) : 0;
    if (dx === 0 && dy === 0) continue;
    a.fromArray(mesh.vertices, i).addScaledVector(x, dx).addScaledVector(y, dy).toArray(vertices, i);
    const position: Point = [vertices[i], vertices[i + 1], vertices[i + 2]];
    if (position.every((value, axis) => value === mesh.vertices[i + axis])) continue;
    const vertex = i / 3;
    moves.push({ vertex, position });
    moved.add(vertex);
  }
  const touched: number[] = [];
  for (let face = 0; face < mesh.faces.length / 3; face++) {
    if (moved.has(mesh.faces[3 * face]) || moved.has(mesh.faces[3 * face + 1]) || moved.has(mesh.faces[3 * face + 2])) {
      touched.push(face);
    }
  }
  const touchedSet = new Set(touched);
  const attached = new Set<number>();
  for (const wall of walls) {
    const seed = wall.find((face) => touchedSet.has(face));
    if (seed === undefined || attached.has(seed)) continue;
    for (const face of connectedSurface(mesh, touched, seed)) attached.add(face);
  }

  // Coordinate bounds can contain a tab or raised detail with no edge path to
  // a moved wall. Restore all vertices outside the wall-connected transition.
  const retained = new Set<number>();
  for (const face of attached) {
    if (hidden.has(mesh.segmentLabels[face])) throw Error("The slot edit touches a hidden face.");
    for (let i = 0; i < 3; i++) retained.add(mesh.faces[3 * face + i]);
  }
  const localMoves = moves.filter(({ vertex }) => {
    if (retained.has(vertex)) return true;
    const offset = vertex * 3;
    a.fromArray(mesh.vertices, offset).toArray(vertices, offset);
    return false;
  });
  for (const face of touched) {
    if (attached.has(face)) continue;
    for (let i = 0; i < 3; i++) {
      const vertex = mesh.faces[3 * face + i];
      if (retained.has(vertex) && moved.has(vertex)) {
        throw Error("A nearby feature meets the slot at a vertex without sharing an edge.");
      }
    }
  }
  preserveThinTriangles(mesh, vertices, attached, moved);
  const finalMoves = localMoves.flatMap(({ vertex }) => {
    const i = 3 * vertex;
    const position: Point = [vertices[i], vertices[i + 1], vertices[i + 2]];
    return position.some((value, axis) => value !== mesh.vertices[i + axis])
      ? [{ vertex, position }]
      : [];
  });
  if (!finalMoves.length) throw Error("No slot vertices could be updated.");

  return { vertices, faceIndices: [...selected].sort((i, j) => i - j), moves: finalMoves };
}
