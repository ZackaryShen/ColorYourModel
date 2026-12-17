import { buildSemanticParts } from "./semanticGeometry";
import type { BandMesh } from "./band";

export type StructureJob = {
  mode: "structure";
  mesh: Pick<BandMesh, "vertices" | "faces">;
  base: boolean;
};
export type StructureGroup = {
  kind: "piece" | "plinth" | "body" | "cap";
  faceIndices: number[];
};

type Mesh = { vertices: ArrayLike<number>; faces: BandMesh["faces"] };
export function bounds(mesh: Mesh, faces: number[]) {
  const min = [Infinity, Infinity, Infinity],
    max = [-Infinity, -Infinity, -Infinity];
  for (const f of faces) {
    for (let i = 0; i < 3; i++) {
      const v = mesh.faces[3 * f + i] * 3;
      for (let k = 0; k < 3; k++) {
        min[k] = Math.min(min[k], mesh.vertices[v + k]);
        max[k] = Math.max(max[k], mesh.vertices[v + k]);
      }
    }
  }
  return { min, max, size: max.map((x, k) => x - min[k]) };
}

// Check the print-bed footprint and the drop in angular coverage above a
// circular foot. A picture of a stand alone cannot create a cut.
function pedestal(mesh: Mesh, faces: number[]) {
  const { min, size } = bounds(mesh, faces);
  const height = size[2];
  if (!(height > 0)) return null;
  const level = (v: number) => (mesh.vertices[v + 2] - min[2]) / height;
  const foot: number[] = [];
  for (const f of faces) {
    if (
      level(mesh.faces[3 * f] * 3) < 0.01 &&
      level(mesh.faces[3 * f + 1] * 3) < 0.01 &&
      level(mesh.faces[3 * f + 2] * 3) < 0.01
    )
      foot.push(f);
  }
  if (!foot.length) return null;
  const b = bounds(mesh, foot);
  const radius = (b.size[0] + b.size[1]) / 4;
  if (
    radius < Math.max(size[0], size[1]) * 0.25 ||
    Math.min(...b.size.slice(0, 2)) < radius * 1.8
  )
    return null;
  const cx = b.min[0] + b.size[0] / 2,
    cy = b.min[1] + b.size[1] / 2;
  // 32 sectors, 1% height slices. Allow a bevel but not isolated toes or a square slab.
  const masks = new Uint32Array(22);
  for (const f of faces) {
    for (let i = 0; i < 3; i++) {
      const v = 3 * mesh.faces[3 * f + i],
        z = Math.floor(level(v) * 100);
      if (z >= masks.length) continue;
      const x = mesh.vertices[v] - cx,
        y = mesh.vertices[v + 1] - cy,
        r = Math.hypot(x, y) / radius;
      if (z === 0 && r > 1.1) return null;
      if (r >= 0.75 && r <= 1.1)
        masks[z] |= 1 << (Math.floor((Math.atan2(y, x) * 16) / Math.PI) & 31);
    }
  }
  function count(n: number) {
    let bits = 0;
    while (n) {
      bits++;
      n &= n - 1;
    }
    return bits;
  }
  if (count(masks[0]) < 28) return null;
  let end = 0;
  for (let i = 1; i < masks.length; i++) {
    if (count(masks[i]) >= 24) end = i;
  }
  if (end < 1 || end >= masks.length - 2) return null;
  const base: number[] = [],
    body: number[] = [];
  for (const f of faces) {
    const z =
      level(3 * mesh.faces[3 * f]) +
      level(3 * mesh.faces[3 * f + 1]) +
      level(3 * mesh.faces[3 * f + 2]);
    (z < (3 * (end + 1)) / 100 ? base : body).push(f);
  }
  if (!base.length || !body.length) return null;
  return { base, body };
}

// Measure overlap in the model's principal XY frame so turning the plate
// doesn't change the ownership of a floating shell. Keep Z and face IDs.
function principalFrame(mesh: Mesh): Mesh {
  const { vertices: v, faces } = mesh;
  let mx = 0,
    my = 0;
  for (let i = 0; i < v.length; i += 3) {
    mx += v[i];
    my += v[i + 1];
  }
  mx /= v.length / 3;
  my /= v.length / 3;
  let xx = 0,
    xy = 0,
    yy = 0;
  for (let i = 0; i < v.length; i += 3) {
    const x = v[i] - mx,
      y = v[i + 1] - my;
    xx += x * x;
    xy += x * y;
    yy += y * y;
  }
  if (Math.hypot(xx - yy, 2 * xy) < 1e-6 * (xx + yy)) return mesh;
  const theta = Math.atan2(2 * xy, xx - yy) / 2,
    c = Math.cos(theta),
    s = Math.sin(theta);
  const vertices = new Float64Array(v.length);
  for (let i = 0; i < v.length; i += 3) {
    const x = v[i] - mx,
      y = v[i + 1] - my;
    vertices[i] = c * x + s * y;
    vertices[i + 1] = -s * x + c * y;
    vertices[i + 2] = v[i + 2];
  }
  return { vertices, faces };
}
export async function structureGroups(
  input: Mesh,
  allowBase: boolean,
): Promise<StructureGroup[]> {
  const mesh = principalFrame(input);
  const count = mesh.faces.length / 3;
  const { parts } = await buildSemanticParts(
    mesh.faces,
    mesh.vertices.length / 3,
    Array.from({ length: count }, (_, i) => i),
  );
  if (parts.size > 2048) return [];
  const shells = Array.from(parts.values(), (faces) => ({
    faces,
    ...bounds(mesh, faces),
  }));
  // Contained voids and small decorative shells travel with their enclosing
  // piece. Never bridge the empty gap between separate parts on the plate.
  shells.sort((a, b) => Math.hypot(...b.size) - Math.hypot(...a.size));
  const roots: typeof shells = [];
  const floor = Math.min(...shells.map((r) => r.min[2]));
  const onBed = (r: (typeof shells)[number]) =>
    r.min[2] <= floor + 0.001 * Math.max(...r.size);
  for (const s of shells) {
    const containers = onBed(s)
      ? []
      : roots.filter((r) =>
          s.min.every((lo, k) => lo >= r.min[k] && s.max[k] <= r.max[k]),
        );
    const parent = containers.length === 1 ? containers[0] : undefined;
    if (parent) {
      for (const f of s.faces) parent.faces.push(f);
    } else roots.push(s);
  }
  // Two intersecting shells can form a compact crown covering the top of
  // a taller figure. Include the surface under it, but never a remote peak.
  if (roots.length === 2) {
    const [main, cap] = roots;
    const h = cap.size[2];
    if (
      h > 0 &&
      h < main.size[2] / 3 &&
      cap.min[2] < main.max[2] &&
      cap.max[2] > main.max[2] &&
      cap.min[2] > main.min[2] + main.size[2] * 0.75 &&
      [0, 1].every(
        (k) =>
          cap.min[k] > main.min[k] &&
          cap.max[k] < main.max[k] &&
          cap.size[k] > h / 2 &&
          cap.size[k] < h * 2,
      )
    ) {
      // Never grow the crown onto a neighboring ridge outside its footprint.
      const crown = cap.faces.slice(),
        body: number[] = [];
      for (const f of main.faces) {
        let inside = true;
        for (let i = 0; i < 3; i++) {
          const k = mesh.faces[f * 3 + i] * 3;
          if (
            mesh.vertices[k + 2] < cap.min[2] ||
            mesh.vertices[k] < cap.min[0] ||
            mesh.vertices[k] > cap.max[0] ||
            mesh.vertices[k + 1] < cap.min[1] ||
            mesh.vertices[k + 1] > cap.max[1]
          )
            inside = false;
        }
        (inside ? crown : body).push(f);
      }
      if (crown.length > cap.faces.length && body.length)
        return [
          { kind: "cap", faceIndices: crown },
          { kind: "body", faceIndices: body },
        ];
    }
  }
  // A floating shell may be a peg, inlay or cap. Attach it only through
  // overlapping bounds to a unique bed-supported component. Two different
  // footprints on the bed must stay separate, even for nested boxes.
  if (roots.length > 1 && roots.length <= 256) {
    const grounded = roots.map(onBed);
    const owners = grounded.map((g, i) => (g ? i : -1));
    const neighbors = roots.map((r, i) =>
      roots.flatMap((s, j) => {
        if (i === j || (grounded[i] && grounded[j])) return [];
        const overlaps = r.min.map(
          (x, k) => Math.min(r.max[k], s.max[k]) - Math.max(x, s.min[k]),
        );
        if (overlaps.some((d) => d <= 0)) return [];
        // Exclude corner-only contacts when adjacent parts interleave.
        const large = overlaps.filter(
          (d, k) => d >= Math.min(s.size[k], r.size[k]) * 0.25,
        );
        return large.length >= 2 ? [j] : [];
      }),
    );
    const seen = new Set<number>();
    for (let i = 0; i < roots.length; i++) {
      if (grounded[i] || seen.has(i)) continue;
      const island = new Set([i]),
        anchors = new Set<number>();
      for (const j of island) {
        seen.add(j);
        for (const k of neighbors[j]) {
          if (grounded[k]) anchors.add(k);
          else island.add(k);
        }
      }
      if (anchors.size === 1) {
        const [anchor] = anchors;
        for (const j of island) owners[j] = anchor;
      }
    }
    for (let i = roots.length - 1; i >= 0; i--)
      if (owners[i] >= 0 && owners[i] !== i) {
        for (const f of roots[i].faces) roots[owners[i]].faces.push(f);
      }
    for (let i = roots.length - 1; i >= 0; i--)
      if (owners[i] >= 0 && owners[i] !== i) roots.splice(i, 1);
  }
  if (allowBase && roots.length === 1) {
    const disc = pedestal(mesh, roots[0].faces);
    if (disc)
      return [
        { kind: "plinth", faceIndices: disc.base },
        { kind: "body", faceIndices: disc.body },
      ];
  }
  if (roots.length < 2 || roots.length > 24) return [];
  return roots.map((r) => ({ kind: "piece", faceIndices: r.faces }));
}
