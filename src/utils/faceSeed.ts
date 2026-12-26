import type { MeshData, SeedPoint } from "../types/mesh";

// Match MeshModel::face_centroid for both a manual click and an eye seed.
export function faceSeed(mesh: Pick<MeshData, "vertices" | "faces" | "faceCount"> | null, faceIndex: number): SeedPoint | null {
  if (!mesh || !Number.isInteger(faceIndex) || faceIndex < 0 || faceIndex >= mesh.faceCount) return null;
  const { vertices, faces } = mesh;
  const offset = 3 * faceIndex;
  const a = 3 * faces[offset], b = 3 * faces[offset + 1], c = 3 * faces[offset + 2];
  const valid = (i: number) => Number.isInteger(i) && i >= 0 && i + 2 < vertices.length;
  if (!valid(a) || !valid(b) || !valid(c)) return null;
  const center = (axis: number) => (vertices[a + axis] + vertices[b + axis] + vertices[c + axis]) / 3;
  return { x: center(0), y: center(1), z: center(2), faceIndex };
}
