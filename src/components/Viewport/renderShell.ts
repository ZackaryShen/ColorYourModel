import {
  Box3,
  BufferAttribute,
  BufferGeometry,
  Matrix4,
  Ray,
  type Intersection,
  type Mesh,
  type Raycaster,
} from "three";

/** Keep shared vertices for area-weighted smoothing, then expand in face order
 * for painting. No padded index, duplicate normal buffer or per-face objects. */
export function expandShell(base: BufferGeometry, capacity: number, compact = true) {
  if (!compact) {
    base.computeVertexNormals();
    const source = base.toNonIndexed();
    const shell = new BufferGeometry();
    for (const key of ["position", "normal"]) {
      const buffer = new Float32Array(capacity * 9);
      buffer.set(source.getAttribute(key).array);
      shell.setAttribute(key, new BufferAttribute(buffer, 3));
    }
    shell.setDrawRange(0, base.index!.count);
    shell.boundingSphere = base.boundingSphere?.clone() ?? null;
    source.dispose();
    return shell;
  }
  const v = base.getAttribute("position").array;
  const index = base.index!.array;
  const normals = new Float32Array(v.length);
  for (let i = 0; i < index.length; i += 3) {
    const a = 3 * index[i],
      b = 3 * index[i + 1],
      c = 3 * index[i + 2];
    const x = v[c] - v[b],
      y = v[c + 1] - v[b + 1],
      z = v[c + 2] - v[b + 2];
    const u = v[a] - v[b],
      w = v[a + 1] - v[b + 1],
      t = v[a + 2] - v[b + 2];
    const nx = y * t - z * w,
      ny = z * u - x * t,
      nz = x * w - y * u;
    for (let k = i; k < i + 3; ++k) {
      const p = 3 * index[k];
      normals[p] += nx;
      normals[p + 1] += ny;
      normals[p + 2] += nz;
    }
  }
  // Signed normalized 16-bit is sufficient for shading. Picking, geometry,
  // export and all brush calculations continue to use original positions.
  for (let i = 0; i < normals.length; i += 3) {
    const x = normals[i],
      y = normals[i + 1],
      z = normals[i + 2];
    const scale = 32767 / (Math.sqrt(x * x + y * y + z * z) || 1);
    normals[i] = Math.round(x * scale);
    normals[i + 1] = Math.round(y * scale);
    normals[i + 2] = Math.round(z * scale);
  }
  const positions = new Float32Array(capacity * 9);
  const smooth = new Int16Array(capacity * 9);
  for (let i = 0; i < index.length; ++i) {
    const j = 3 * index[i],
      k = 3 * i;
    positions[k] = v[j];
    positions[k + 1] = v[j + 1];
    positions[k + 2] = v[j + 2];
    smooth[k] = normals[j];
    smooth[k + 1] = normals[j + 1];
    smooth[k + 2] = normals[j + 2];
  }
  const shell = new BufferGeometry();
  shell.setAttribute("position", new BufferAttribute(positions, 3));
  shell.setAttribute("normal", new BufferAttribute(smooth, 3, true));
  shell.setDrawRange(0, index.length);
  shell.boundingSphere = base.boundingSphere?.clone() ?? null;
  return shell;
}

// Until the worker returns, only test contiguous runs of blocks hit by the
// ray. Delegate triangle intersections to Three so materials and IDs agree.
const blockSize = 64 * 3;
function boundBlocks(geometry: BufferGeometry) {
  const pos = geometry.getAttribute("position") as BufferAttribute;
  const { start, count } = geometry.drawRange;
  const end = Math.min(start + count, pos.count);
  const bounds = new Float32Array(Math.ceil((end - start) / blockSize) * 6);
  const v = pos.array;
  for (let i = start, j = 0; i < end; i += blockSize, j += 6) {
    let x = Infinity,
      y = Infinity,
      z = Infinity,
      a = -Infinity,
      b = -Infinity,
      c = -Infinity;
    const limit = Math.min(i + blockSize, end) * 3;
    for (let k = 3 * i; k < limit; k += 3) {
      x = Math.min(x, v[k]);
      y = Math.min(y, v[k + 1]);
      z = Math.min(z, v[k + 2]);
      a = Math.max(a, v[k]);
      b = Math.max(b, v[k + 1]);
      c = Math.max(c, v[k + 2]);
    }
    bounds[j] = x;
    bounds[j + 1] = y;
    bounds[j + 2] = z;
    bounds[j + 3] = a;
    bounds[j + 4] = b;
    bounds[j + 5] = c;
  }
  return { bounds, start, count, end, version: pos.version };
}

const blocks = new WeakMap<BufferGeometry, ReturnType<typeof boundBlocks>>();

export function raycastBlocks(raycaster: Raycaster, mesh: Mesh) {
  const geometry = mesh.geometry;
  const hits: Intersection[] = [];
  if (!mesh.layers.test(raycaster.layers)) return hits;
  const { start, count } = geometry.drawRange;
  let info = blocks.get(geometry);
  if (
    !info ||
    info.start !== start ||
    info.count !== count ||
    info.version !== (geometry.getAttribute("position") as BufferAttribute).version
  ) {
    info = boundBlocks(geometry);
    blocks.set(geometry, info);
  }
  const { bounds, end } = info;
  const ray = new Ray().copy(raycaster.ray).applyMatrix4(new Matrix4().copy(mesh.matrixWorld).invert());
  const box = new Box3();
  let first = -1;
  try {
    for (let i = start, j = 0; j <= bounds.length; i += blockSize, j += 6) {
      if (j < bounds.length) {
        box.min.fromArray(bounds, j);
        box.max.fromArray(bounds, j + 3);
        if (ray.intersectsBox(box)) {
          if (first < 0) first = i;
          continue;
        }
      }
      if (first >= 0) {
        geometry.setDrawRange(first, Math.min(i, end) - first);
        mesh.raycast(raycaster, hits);
        first = -1;
      }
    }
  } finally {
    geometry.setDrawRange(start, count);
  }
  return hits.sort((a, b) => a.distance - b.distance);
}

export function releaseBlocks(geometry: BufferGeometry) {
  blocks.delete(geometry);
}
