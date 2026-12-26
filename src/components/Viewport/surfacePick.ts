import { DoubleSide, type BufferGeometry, type Ray } from "three";
import type { MeshBVH } from "three-mesh-bvh";
import { pickedChild } from "./brushBuffers";

// The picking tree uses the original triangles. Only resolve a split
// child if its label can affect visibility.
export function visibleSurface(
  tree: MeshBVH,
  geometry: BufferGeometry,
  hidden: Set<number>,
  labels: ArrayLike<number>
) {
  return (ray: Ray) => {
    const first = tree.raycastFirst(ray, DoubleSide);
    if (!first) return;
    if (!hidden.size) return first;
    const visible = (hit: typeof first) =>
      hit.faceIndex != null && !hidden.has(labels[pickedChild(geometry, hit.faceIndex, hit.point)]);
    if (visible(first)) return first;
    let best: typeof first | undefined;
    for (const hit of tree.raycast(ray, DoubleSide)) {
      if ((!best || hit.distance < best.distance) && visible(hit)) best = hit;
    }
    return best;
  };
}
