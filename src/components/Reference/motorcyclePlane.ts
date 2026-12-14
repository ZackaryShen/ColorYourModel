import type { MeshData } from "../../types/mesh";

type Triple = [number, number, number];

// Find a center seam on a split assembly. Opposite, coplanar facets must
// each span meaningful area. A single outer wall must never define depth.
export function lateralMeasure(
  mesh: Pick<MeshData, "faces" | "vertices">,
  center: Triple,
  radius: number,
  facing: Triple,
  scale: number,
) {
  const { faces, vertices: v } = mesh;
  const [cx, cy, cz] = center;
  const facets = [];
  // Ignore very small triangles. Bound the scan for dense production meshes.
  const stride = 3 * Math.max(1, Math.ceil(faces.length / 900000));
  for (let i = 0; i < faces.length; i += stride) {
    const a = faces[i] * 3,
      b = faces[i + 1] * 3,
      c = faces[i + 2] * 3;
    const ux = v[b] - v[a],
      uy = v[b + 1] - v[a + 1],
      uz = v[b + 2] - v[a + 2];
    const vx = v[c] - v[a],
      vy = v[c + 1] - v[a + 1],
      vz = v[c + 2] - v[a + 2];
    const x = uy * vz - uz * vy,
      y = uz * vx - ux * vz,
      z = ux * vy - uy * vx;
    const area = Math.sqrt(x * x + y * y + z * z);
    if (area < radius * radius * 0.001 || !area) continue;
    const dot = (facing[0] * x + facing[1] * y + facing[2] * z) / area;
    // Limit the search to planes within 30 degrees of the current side view.
    if (Math.abs(dot) < Math.cos(Math.PI / 6)) continue;
    const d = ((v[a] - cx) * x + (v[a + 1] - cy) * y + (v[a + 2] - cz) * z) / area;
    if (Math.abs(d) > radius * 0.05) continue;
    facets.push({ x: x / area, y: y / area, z: z / area, d, area });
  }
  facets.sort((a, b) => b.area - a.area);
  const candidates = facets.slice(0, 64);
  const seam = candidates.find((a) =>
    candidates.some((b) => a.x * b.x + a.y * b.y + a.z * b.z < -0.99999 && Math.abs(a.d + b.d) < radius * 0.001),
  );
  const { x, y, z, d } = seam ?? { x: facing[0], y: facing[1], z: facing[2], d: 0 };
  const measure = (indices: number[]): [number, number] | undefined => {
    let min = Infinity,
      max = -Infinity;
    for (const f of indices)
      for (let j = 0; j < 3; j++) {
        const k = 3 * faces[3 * f + j];
        const depth = (v[k] - cx) * x + (v[k + 1] - cy) * y + (v[k + 2] - cz) * z - d;
        min = Math.min(min, depth);
        max = Math.max(max, depth);
      }
    return min <= max ? [min * scale, max * scale] : undefined;
  };
  return Object.assign(measure, { normal: [x, y, z] as Triple });
}
