import { childPicker } from "./childPicker";
import { BufferAttribute, BufferGeometry, Triangle, Vector3 } from "three";
import type { MeshData } from "../../types/mesh";

// A narrow stroke on the 1.88M-face fixture creates ~98k children. Keep
// at most 6.25% extra, capped at 9.75 MiB per copy of the compact attributes.
export const faceCapacity = (n: number) => n + Math.min(131072, Math.ceil(n / 16));
type Buffers = {
  base: BufferGeometry;
  geometry: BufferGeometry;
  colors: MeshData["faceColors"];
};
export const brushBuffers = new WeakMap<MeshData["faces"], Buffers>();

// Only buffers allocated here may be extended. Imported views share one IPC
// response and an older index may still belong to the live raycast tree.
const owned = new WeakSet<ArrayBufferLike>();
export function extendSurface(mesh: MeshData, count: number, vertexCount: number) {
  const cache = brushBuffers.get(mesh.faces);
  const canReuse = cache?.geometry.userData.pickSnapshot && cache.colors === mesh.faceColors;
  const reserve = faceCapacity(count) - count;
  function extend<T extends Float32Array | Uint32Array | Uint8Array>(
    Type: new (buffer: ArrayBufferLike, offset: number, length: number) => T,
    data: T | number[],
    length: number,
    extra: number,
    bytes: number,
    frozen?: ArrayBufferLike
  ) {
    if (
      canReuse &&
      !Array.isArray(data) &&
      data.byteOffset === 0 &&
      data.buffer !== frozen &&
      owned.has(data.buffer) &&
      data.buffer.byteLength >= length * bytes
    ) {
      return new Type(data.buffer, 0, length);
    }
    const buffer = new ArrayBuffer((length + extra) * bytes);
    const view = new Type(buffer, 0, length);
    view.set(data);
    owned.add(buffer);
    return view;
  }
  return {
    vertices: extend(
      Float32Array,
      mesh.vertices,
      vertexCount * 3,
      reserve * 3,
      4,
      cache?.base.attributes.position?.array.buffer
    ),
    faces: extend(Uint32Array, mesh.faces, count * 3, reserve * 3, 4, cache?.base.index?.array.buffer),
    segmentLabels: extend(Uint32Array, mesh.segmentLabels, count, reserve, 4),
    faceColors: extend(Uint8Array, mesh.faceColors, count * 4, reserve * 4, 1),
  };
}

// The original triangles still describe exactly the same surface. Keep the
// original picking BVH and resolve a hit only among that triangle's children.
type SplitLookup = { first: number; roots: Uint32Array; children: Map<number, number[]> };
const splitLookups = new WeakMap<BufferGeometry, SplitLookup>();

function rootFace(lookup: SplitLookup, id: number) {
  const stored = id >= lookup.first && lookup.roots[id - lookup.first];
  return stored ? stored - 1 : id;
}

export function originalFace(geometry: BufferGeometry, id: number) {
  const lookup = splitLookups.get(geometry);
  return lookup ? rootFace(lookup, id) : id;
}

const familyPickers = new WeakMap<number[], ReturnType<typeof childPicker>>();

export function pickedChild(geometry: BufferGeometry, id: number, p: Vector3) {
  const candidates = splitLookups.get(geometry)?.children.get(id);
  if (!candidates) return id;
  let pick = familyPickers.get(candidates);
  if (!pick) {
    const pos = geometry.getAttribute("position");
    pick = childPicker(candidates, (tri, f) => {
      tri.a.fromBufferAttribute(pos, f * 3);
      tri.b.fromBufferAttribute(pos, f * 3 + 1);
      tri.c.fromBufferAttribute(pos, f * 3 + 2);
    });
    familyPickers.set(candidates, pick);
  }
  return pick(p);
}

// Three uploads partial ranges instead of the whole attribute if any are
// pending. Preserve a full refresh across undo + another edit in one frame.
export function uploadAll(attr: BufferAttribute) {
  attr.clearUpdateRanges();
  if (attr.version > 0) attr.addUpdateRange(0, attr.array.length);
  attr.needsUpdate = true;
}

const pageShift = 10;
const pageSize = 1 << pageShift;

// Merge nearby edits into pages. One min/max range often spans the entire
// model even when only two small disjoint islands changed.
export function uploadFaces(attr: BufferAttribute, faces: Iterable<number>, width: number) {
  const pages = new Set<number>();
  for (const id of faces) pages.add(id >>> pageShift);
  uploadPages(
    attr,
    [...pages].sort((a, b) => a - b),
    width
  );
}

function uploadPages(attr: BufferAttribute, pages: number[], width: number) {
  const full = attr.updateRanges[0];
  if (full?.start === 0 && full.count === attr.array.length) {
    // WebGLAttributes retains ranges on buffer creation. The next edit
    // still has to advance the version even when no new range is needed.
    attr.needsUpdate = true;
    return;
  }
  let start = -1,
    end = -1;
  const flush = () => {
    if (start >= 0) attr.addUpdateRange(start * width, Math.min(end * width, attr.array.length) - start * width);
  };
  for (const page of pages) {
    if (page * pageSize !== end) {
      flush();
      start = page * pageSize;
    }
    end = (page + 1) * pageSize;
  }
  flush();
  if (start >= 0) attr.needsUpdate = true;
}

export function patchGeometry(
  previous: MeshData,
  mesh: MeshData,
  parents: number[] | Uint32Array,
  painted: Uint32Array
) {
  const buffers = brushBuffers.get(previous.faces);
  if (!buffers || buffers.colors !== previous.faceColors) return;
  const { geometry } = buffers;
  if (!geometry.userData.pickSnapshot) return;
  const pos = geometry.getAttribute("position") as BufferAttribute;
  if (pos.count < mesh.faceCount * 3) return;
  const norm = geometry.getAttribute("normal") as BufferAttribute;
  const colors = geometry.getAttribute("color") as BufferAttribute;
  const label = geometry.getAttribute("aSegLabel") as BufferAttribute;
  const hidden = geometry.getAttribute("aHidden") as BufferAttribute;
  const lookup: SplitLookup = splitLookups.get(geometry) ?? {
    first: previous.faceCount,
    roots: new Uint32Array(pos.count / 3 - previous.faceCount),
    children: new Map(),
  };
  // Only the original faces are scattered. The new children form a single
  // suffix, shared by all attributes, irrespective of their original parent.
  const pages = new Set<number>();
  for (let page = previous.faceCount >>> pageShift; page * pageSize < mesh.faceCount; page++) pages.add(page);
  const tri = new Triangle(),
    p = new Vector3(),
    normal = new Vector3(),
    weights = new Vector3();
  const na = new Vector3(),
    nb = new Vector3(),
    nc = new Vector3();
  // A child may share the same corner with several siblings. Keep only
  // the most recent occurrences for this parent. Collisions cost a cache miss.
  const recent = new Int32Array(128).fill(-1);
  const positions = pos.array,
    normals = norm.array;
  const write = (id: number, firstCorner: number) => {
    for (let index = id * 3; index < id * 3 + 3; index++) {
      const vertex = mesh.faces[index],
        offset = 3 * index;
      p.fromArray(mesh.vertices, 3 * vertex);
      positions[offset] = p.x;
      positions[offset + 1] = p.y;
      positions[offset + 2] = p.z;
      label.array[index] = mesh.segmentLabels[id];
      const key = vertex & (recent.length - 1);
      const sibling = recent[key];
      if (sibling >= firstCorner && mesh.faces[sibling] === vertex) {
        normals[offset] = normals[3 * sibling];
        normals[offset + 1] = normals[3 * sibling + 1];
        normals[offset + 2] = normals[3 * sibling + 2];
      } else {
        tri.getBarycoord(p, weights);
        normal
          .copy(na)
          .multiplyScalar(weights.x)
          .addScaledVector(nb, weights.y)
          .addScaledVector(nc, weights.z)
          .normalize();
        norm.setXYZ(index, normal.x, normal.y, normal.z);
      }
      recent[key] = index;
    }
  };
  // The native delta groups appended children by original face.
  for (let i = 0; i < parents.length;) {
    const parent = parents[i],
      first = 3 * parent;
    tri.a.fromBufferAttribute(pos, first);
    tri.b.fromBufferAttribute(pos, first + 1);
    tri.c.fromBufferAttribute(pos, first + 2);
    na.fromBufferAttribute(norm, first);
    nb.fromBufferAttribute(norm, first + 1);
    nc.fromBufferAttribute(norm, first + 2);
    const root = rootFace(lookup, parent);
    const children = lookup.children.get(root) ?? [root];
    pages.add(parent >>> pageShift);
    const firstChild = 3 * (previous.faceCount + i);
    write(parent, firstChild);
    do {
      const id = previous.faceCount + i++;
      write(id, firstChild);
      lookup.roots[id - lookup.first] = root + 1;
      children.push(id);
      for (let j = 0; j < 3; j++) hidden.setX(3 * id + j, hidden.getX(first));
    } while (parents[i] === parent);
    lookup.children.set(root, children);
  }
  splitLookups.set(geometry, lookup);
  const writeColor = (id: number) => {
    const o = id * 4;
    for (let j = id * 9; j < id * 9 + 9; j += 3) {
      colors.array[j] = mesh.faceColors[o];
      colors.array[j + 1] = mesh.faceColors[o + 1];
      colors.array[j + 2] = mesh.faceColors[o + 2];
    }
  };
  const changed = [...pages].sort((a, b) => a - b);
  for (const id of painted) {
    if (id >= previous.faceCount) continue;
    writeColor(id);
    pages.add(id >>> pageShift);
  }
  for (let id = previous.faceCount; id < mesh.faceCount; id++) writeColor(id);
  uploadPages(pos, changed, 9);
  uploadPages(norm, changed, 9);
  uploadPages(
    colors,
    [...pages].sort((a, b) => a - b),
    9
  );
  uploadPages(label, changed, 3);
  uploadPages(hidden, changed, 3);
  geometry.setDrawRange(0, mesh.faceCount * 3);
  geometry.userData.segLabelId = mesh.segmentLabels;
  const visibility = geometry.userData.visibility;
  if (visibility?.labels === previous.segmentLabels) visibility.labels = mesh.segmentLabels;
  geometry.userData.colorSource = mesh.faceColors;
  brushBuffers.delete(previous.faces);
  brushBuffers.set(mesh.faces, { ...buffers, colors: mesh.faceColors });
}
