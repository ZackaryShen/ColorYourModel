import { Ray, Vector3 } from "three";
import type { Point } from "./referenceGeometry";
import type { SemanticReliefProposal, SemanticReliefRaster } from "./semanticReliefGeometry";

type Axis = readonly [number, number, number];

export interface CavityWallFaces {
  left: number[];
  right: number[];
  rear: number[];
  axes: { lateral: Axis; inward: Axis; up: Axis };
}

export interface CavityMesh {
  vertices: ArrayLike<number>;
  faces: ArrayLike<number>;
  raycast: (ray: Ray) => { face: number; distance: number } | null;
}

export interface CavityOptions {
  ownerFaces: readonly number[];
  rearSeed: readonly number[];
  up: readonly [number, number, number];
  active?: () => boolean;
}

interface WallFace {
  id: number;
  vertices: [number, number, number];
  center: Vector3;
  normal: Vector3;
  area: number;
}

function wallAdjacency(faces: Iterable<WallFace>) {
  const edges = new Map<string, WallFace[]>();
  for (const face of faces) {
    const [a, b, c] = face.vertices;
    for (const [v, w] of [[a, b], [b, c], [c, a]]) {
      const key = v < w ? `${v}/${w}` : `${w}/${v}`;
      const incidents = edges.get(key);
      if (incidents) incidents.push(face);
      else edges.set(key, [face]);
    }
  }
  const links = new Map<number, WallFace[]>();
  for (const adjacent of edges.values()) {
    if (adjacent.length !== 2) continue;
    for (const [face, neighbor] of [adjacent, [adjacent[1], adjacent[0]]]) {
      const neighbors = links.get(face.id);
      if (neighbors) neighbors.push(neighbor);
      else links.set(face.id, [neighbor]);
    }
  }
  return links;
}

function connectedWall(links: ReadonlyMap<number, WallFace[]>, accepts: (face: WallFace) => boolean,
  seeds: readonly number[]) {
  const visited = new Set(seeds);
  const queue = [...visited];
  for (let i = 0; i < queue.length; i++) for (const neighbor of links.get(queue[i]) ?? []) {
    if (visited.has(neighbor.id) || !accepts(neighbor)) continue;
    visited.add(neighbor.id);
    queue.push(neighbor.id);
  }
  return queue.sort((a, b) => a - b);
}

function wallBounds(mesh: CavityMesh, faces: readonly number[], axis: Vector3) {
  const value = new Vector3();
  let low = Infinity, high = -Infinity;
  for (const face of faces) for (let vertex = 0; vertex < 3; vertex++) {
    const coordinate = value.fromArray(mesh.vertices, mesh.faces[face * 3 + vertex] * 3).dot(axis);
    low = Math.min(low, coordinate);
    high = Math.max(high, coordinate);
  }
  return [low, high] as const;
}

/** Find separate connected originals by casting outward through the cavity from a known rear wall. */
export async function findRecessWallFaces(mesh: CavityMesh, options: CavityOptions): Promise<CavityWallFaces | null> {
  const { ownerFaces, rearSeed, up, active = () => true } = options;
  const vertical = new Vector3(...up).normalize();
  const faces = new Map<number, WallFace>();
  const corner = [new Vector3(), new Vector3(), new Vector3()];
  const normal = new Vector3(), edge = new Vector3();
  let start = performance.now();
  for (const [i, id] of ownerFaces.entries()) {
    if ((i & 1023) === 0) {
      if (!active()) return null;
      if (performance.now() - start > 10) {
        await new Promise<void>(resolve => setTimeout(resolve, 0));
        if (!active()) return null;
        start = performance.now();
      }
    }
    if (!Number.isInteger(id) || id < 0 || 3 * id + 2 >= mesh.faces.length || faces.has(id)) continue;
    const ids: WallFace["vertices"] = [mesh.faces[3 * id], mesh.faces[3 * id + 1], mesh.faces[3 * id + 2]];
    ids.forEach((vertex, index) => corner[index].fromArray(mesh.vertices, 3 * vertex));
    normal.subVectors(corner[1], corner[0]).cross(edge.subVectors(corner[2], corner[0]));
    const area = normal.length();
    if (!Number.isFinite(area) || area <= 0) continue;
    faces.set(id, { id, vertices: ids, center: corner[0].clone().add(corner[1]).add(corner[2]).divideScalar(3),
      normal: normal.clone().divideScalar(area), area });
  }

  const seed = rearSeed.flatMap(id => faces.get(id) ?? []);
  if (!seed.length || seed.length !== rearSeed.length) return null;
  const directions = [...seed].sort((a, b) => b.area - a.area).slice(0, 64);
  let bestSupport = 0;
  let inward = new Vector3();
  for (const direction of directions) {
    const support = seed.reduce((total, face) => direction.normal.dot(face.normal) >= .990 ? total + face.area : total, 0);
    if (support > bestSupport) {
      bestSupport = support;
      inward = direction.normal.clone();
    }
  }
  if (bestSupport < seed.reduce((total, face) => total + face.area, 0) * .65) return null;
  inward.addScaledVector(vertical, -inward.dot(vertical));
  if (inward.length() < .85 || !vertical.lengthSq()) return null;
  inward.normalize();
  const lateral = new Vector3().crossVectors(vertical, inward).normalize();
  const alignedSeed = seed.filter(face => face.normal.dot(inward) >= .990);
  const alignedArea = alignedSeed.reduce((total, face) => total + face.area, 0);
  if (!alignedArea) return null;
  const [sx0, sx1] = wallBounds(mesh, rearSeed, lateral);
  const [sz0, sz1] = wallBounds(mesh, rearSeed, vertical);
  const span = Math.max(sx1 - sx0, sz1 - sz0);
  const plane = alignedSeed.reduce((total, face) => total + face.center.dot(inward) * face.area, 0) / alignedArea;
  const sameRear = (face: WallFace) => face.normal.dot(inward) >= .93 &&
    Math.abs(face.center.dot(inward) - plane) <= span * .013;
  const links = wallAdjacency(faces.values());
  const rear = connectedWall(links, sameRear, alignedSeed.filter(sameRear).map(face => face.id));
  if (!rear.length || !active()) return null;
  const [left, right] = wallBounds(mesh, rear, lateral);
  const [bottom, top] = wallBounds(mesh, rear, vertical);
  const width = right - left, height = top - bottom;
  if (width <= 0 || height <= 0) return null;

  const ray = new Ray();
  const leftDirection = lateral.clone().negate();
  const rightDirection = lateral;
  const isInsideSide = (face: WallFace, direction: Vector3) =>
    face.normal.dot(direction) < -.58 && Math.abs(face.normal.dot(vertical)) < .38;
  function hitSide(direction: Vector3) {
    ray.direction.copy(direction);
    const hit = mesh.raycast(ray);
    if (!hit || !Number.isFinite(hit.distance) || hit.distance < width * .14 || hit.distance > width * .74) return null;
    const face = faces.get(hit.face);
    return face && isInsideSide(face, direction) ? hit : null;
  }
  // Both opposing walls must support the same depth range. A narrow transition may interrupt it.
  const depthSteps = 96, verticalSteps = 64;
  const first = plane + height * .025;
  const [, forwardLimit] = wallBounds(mesh, [...faces.keys()], inward);
  if (forwardLimit <= first) return null;
  const step = (forwardLimit - first) / depthSteps;
  const bands: { left: number[]; right: number[]; distance: number }[] = [];
  for (let column = 0; column < depthSteps; column++) {
    if ((column & 3) === 0) {
      if (!active()) return null;
      if (performance.now() - start > 10) {
        await new Promise<void>(resolve => setTimeout(resolve, 0));
        if (!active()) return null;
        start = performance.now();
      }
    }
    const depth = first + (column + .5) * step;
    const band = { left: [] as number[], right: [] as number[], distance: 0 };
    const distances: number[] = [];
    for (let row = 0; row < verticalSteps; row++) {
      const elevation = bottom + height * (.08 + .84 * (row + .5) / verticalSteps);
      ray.origin.copy(lateral).multiplyScalar((left + right) / 2)
        .addScaledVector(inward, depth).addScaledVector(vertical, elevation);
      const a = hitSide(leftDirection), b = hitSide(rightDirection);
      if (!a || !b || Math.abs(a.distance - b.distance) > width * .23) continue;
      band.left.push(a.face);
      band.right.push(b.face);
      distances.push((a.distance + b.distance) * .5);
    }
    distances.sort((a, b) => a - b);
    band.distance = distances[Math.floor(distances.length / 2)] ?? 0;
    bands.push(band);
  }
  const runs: { start: number; end: number }[] = [];
  let current: { start: number; end: number } | undefined;
  for (const [index, band] of bands.entries()) {
    if (band.left.length < verticalSteps * .20) {
      current = undefined;
      continue;
    }
    if (current && Math.abs(band.distance - bands[index - 1].distance) <= width * .12) {
      current.end = index + 1;
    } else {
      current = { start: index, end: index + 1 };
      runs.push(current);
    }
  }
  const substantial = runs.filter(run => run.end - run.start >= depthSteps * .09);
  if (!substantial.length || substantial[0].start > depthSteps * .14) return null;
  const gap = substantial.findIndex((run, index) =>
    index > 0 && run.start - substantial[index - 1].end > depthSteps * .08);
  const linked = gap < 0 ? substantial : substantial.slice(0, gap);
  const main = linked.sort((a, b) => (b.end - b.start) - (a.end - a.start))[0];
  const paired = bands.slice(main.start, main.end);
  const distances = paired.map(band => band.distance).sort((a, b) => a - b);
  const wallDistance = distances[Math.floor(distances.length / 2)];
  const begin = first + main.start * step;
  const end = first + main.end * step;
  function side(direction: Vector3, role: "left" | "right") {
    const fitsWall = (face: WallFace) => {
      const depth = face.center.dot(inward);
      const distance = Math.abs(face.center.dot(lateral) - (left + right) / 2);
      return depth > begin - .07 * height && depth < end + .11 * height &&
        Math.abs(distance - wallDistance) < .11 * width && isInsideSide(face, direction);
    };
    const seeds = paired.flatMap(band => band[role]).filter(id => fitsWall(faces.get(id)!));
    return connectedWall(links, fitsWall, seeds);
  }
  const leftWall = side(leftDirection, "left"), rightWall = side(rightDirection, "right");
  if (!leftWall.length || !rightWall.length) return null;
  return { left: leftWall, right: rightWall, rear,
    axes: { lateral: lateral.toArray(), inward: inward.toArray(), up: vertical.toArray() } };
}

/** Largest connected foreground region and its distance to the nearest invalid sample. */
export function cavityMaskInterior(mask: Uint8Array, width: number, height: number) {
  const labels = new Uint32Array(mask.length);
  const queue = new Uint32Array(mask.length);
  let biggest = 0, best = 0, label = 0;
  for (let i = 0; i < mask.length; i++) {
    if (!mask[i] || labels[i]) continue;
    label++;
    labels[i] = label;
    queue[0] = i;
    let size = 1;
    const add = (j: number) => {
      if (!mask[j] || labels[j]) return;
      labels[j] = label;
      queue[size++] = j;
    };
    for (let q = 0; q < size; q++) {
      const at = queue[q], x = at % width;
      if (x > 0) add(at - 1);
      if (x < width - 1) add(at + 1);
      if (at >= width) add(at - width);
      if (at + width < mask.length) add(at + width);
    }
    if (size > biggest) {
      biggest = size;
      best = label;
    }
  }
  if (!biggest) return null;
  const distances = Uint16Array.from(labels, value => value === best ? 65535 : 0);
  let left = width, top = height, right = 0, bottom = 0;
  for (let i = 0; i < mask.length; i++) {
    if (!distances[i]) continue;
    const x = i % width, y = Math.floor(i / width);
    left = Math.min(left, x); top = Math.min(top, y);
    right = Math.max(right, x + 1); bottom = Math.max(bottom, y + 1);
    distances[i] = Math.min(x ? distances[i - 1] + 1 : 1, y ? distances[i - width] + 1 : 1);
  }
  let peak = 0, point = 0;
  for (let i = mask.length - 1; i >= 0; i--) {
    if (!distances[i]) continue;
    const x = i % width;
    distances[i] = Math.min(distances[i], x + 1 < width ? distances[i + 1] + 1 : 1,
      i + width < mask.length ? distances[i + width] + 1 : 1);
    if (distances[i] <= peak) continue;
    peak = distances[i];
    point = i;
  }
  return { count: biggest, left, top, right, bottom, distances, radius: peak, point };
}

function visibleCavityPatch(
  faceIds: readonly number[], raster: SemanticReliefRaster, id: number,
) {
  const { width, height, firstHit } = raster;
  if (!faceIds.length || firstHit.length !== width * height) return null;
  const allowed = new Set(faceIds);
  const mask = Uint8Array.from(firstHit, face => Number(allowed.has(face)));
  const region = cavityMaskInterior(mask, width, height);
  if (!region || region.count < Math.max(24, .0005 * mask.length) ||
      region.radius < Math.max(2, .005 * Math.min(width, height))) return null;
  const visible = new Set<number>();
  for (let i = 0; i < firstHit.length; i++) if (region.distances[i]) visible.add(firstHit[i]);
  const proposal: SemanticReliefProposal = { id, faceIndices: [...visible].sort((a, b) => a - b),
    bbox: [region.left / width, region.top / height, region.right / width, region.bottom / height],
    point: [(region.point % width + .5) / width, (Math.floor(region.point / width) + .5) / height],
    pixels: region.count, polygon: [], angles: [] };
  return { proposal, region, visible };
}

/** A side assignment only owns the triangles first hit by the user's locked camera. */
export function prepareVisibleCavitySide(
  faceIds: readonly number[], raster: SemanticReliefRaster, id: number,
): SemanticReliefProposal | null {
  return visibleCavityPatch(faceIds, raster, id)?.proposal ?? null;
}

export function prepareManualCavitySide(faceIds: readonly number[], raster: SemanticReliefRaster, id: number) {
  const patch = visibleCavityPatch(faceIds, raster, id);
  if (!patch) return null;
  const { width, height } = raster;
  const { proposal, region, visible } = patch;
  const radius = 4;
  const acceptsPixel = (x: number, y: number) => {
    if (x < radius || y < radius || x >= width - radius || y >= height - radius) return false;
    for (let dy = -radius; dy <= radius; dy++) {
      for (let dx = -radius; dx <= radius; dx++) {
        if (dx * dx + dy * dy <= radius * radius && !region.distances[(y + dy) * width + x + dx]) return false;
      }
    }
    return true;
  };
  let cue = region.point;
  if (!acceptsPixel(cue % width, Math.floor(cue / width))) {
    cue = region.distances.findIndex((distance, i) =>
      distance > radius && acceptsPixel(i % width, Math.floor(i / width)));
    if (cue < 0) return null;
    proposal.point = [(cue % width + .5) / width, (Math.floor(cue / width) + .5) / height];
  }
  return {
    proposal,
    acceptsPick(point: Point, face: number | null) {
      // Adjacent triangles can differ between BVH and raster at their common edge.
      return face !== null && visible.has(face) && point.every(value => value >= 0 && value < 1) &&
        acceptsPixel(Math.floor(point[0] * width), Math.floor(point[1] * height));
    },
  };
}

export function requestsCavityRear(focus: string): boolean {
  const requested = focus.split(/排除|不包括|不包含|避免|避开|\bexclud(?:e[sd]?|ing)\b|\bwithout\b|\bavoid\b/i, 1)[0];
  return /后(?:侧|方)?的?(?:内壁|槽壁)|(?:内壁|槽壁)后(?:侧|方)|\b(?:rear|back)\s+(?:(?:inner|interior|recess)\s+)?walls?\b|\b(?:inner|interior)\s+walls?\s+(?:at|on)\s+(?:the\s+)?(?:rear|back)\b/i.test(requested);
}

/** Pick the largest existing wall proposal made entirely of visible physical rear faces. */
export function chooseCavityRearProposal(
  rearFaces: readonly number[], proposals: readonly SemanticReliefProposal[], raster: SemanticReliefRaster,
): SemanticReliefProposal | undefined {
  const visible = prepareVisibleCavitySide(rearFaces, raster, 0);
  if (!visible) return undefined;
  const rear = new Set(visible.faceIndices);
  return proposals.filter(proposal => proposal.faceIndices.length && proposal.faceIndices.every(face => rear.has(face)))
    .sort((a, b) => b.pixels - a.pixels)[0];
}

/** Keep directional wall requests separate from a general recess request. */
export function requestedCavitySides(focus: string): readonly ("left" | "right")[] {
  const text = focus.toLowerCase().split(/排除|不包括|不包含|避免|避开|\bexclud(?:e[sd]?|ing)\b|\bwithout\b|\bavoid\b/, 1)[0];
  const walls = /内壁|側壁|侧壁|槽壁|\b(?:inner|interior|side)\s+walls?\b|\bwalls?\s+(?:of|in)\s+(?:the\s+)?(?:cavity|recess)\b/;
  if (!walls.test(text)) return [];
  if (/左右\s*(?:两侧|两边|侧)?\s*(?:内壁|側壁|侧壁|槽壁)|\b(?:left and right|right and left)\s+(?:inner\s+|interior\s+|side\s+)?walls?\b/.test(text)) {
    return ["left", "right"];
  }
  const left = /左(?:侧|边)?\s*(?:的)?\s*(?:内壁|側壁|侧壁|槽壁)|\bleft(?:[- ]hand)?\s+(?:inner\s+|interior\s+|side\s+)?walls?\b/.test(text);
  const right = /右(?:侧|边)?\s*(?:的)?\s*(?:内壁|側壁|侧壁|槽壁)|\bright(?:[- ]hand)?\s+(?:inner\s+|interior\s+|side\s+)?walls?\b/.test(text);
  return [...(left ? ["left" as const] : []), ...(right ? ["right" as const] : [])];
}
