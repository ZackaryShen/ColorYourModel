import { BufferAttribute, BufferGeometry, Triangle, Vector3 } from "three";
import { MeshBVH } from "three-mesh-bvh";

// A fine stroke on a low-poly model can create thousands of children of a
// single face. Index only that family, never a neighbouring or occluded shell.
export function childPicker(ids: number[], read: (triangle: Triangle, id: number) => void) {
  const tri = new Triangle(),
    closest = new Vector3();
  let tree: MeshBVH | undefined;
  let size = 0,
    queries = 0;
  return (point: Vector3) => {
    if (size !== ids.length) {
      tree = undefined;
      size = ids.length;
      queries = 0;
    }
    // One-off queued picks and small splits are cheaper to scan directly.
    if (!tree && size >= 128 && ++queries >= 4) {
      const positions = new Float32Array(size * 9);
      for (let i = 0; i < size; i++) {
        read(tri, ids[i]);
        tri.a.toArray(positions, 9 * i);
        tri.b.toArray(positions, 9 * i + 3);
        tri.c.toArray(positions, 9 * i + 6);
      }
      const geometry = new BufferGeometry();
      geometry.setAttribute("position", new BufferAttribute(positions, 3));
      tree = new MeshBVH(geometry, { indirect: true } as never);
    }
    let best = Infinity,
      index = 0;
    const visit = (triangle: Triangle, i: number) => {
      const distance = triangle.closestPointToPoint(point, closest).distanceToSquared(point);
      if (distance < best || (distance === best && i < index)) {
        best = distance;
        index = i;
      }
    };
    if (tree) {
      tree.shapecast({
        boundsTraverseOrder: (box) => box.clampPoint(point, closest).distanceToSquared(point),
        intersectsBounds: (_, __, score) => score === undefined || score <= best,
        intersectsTriangle: visit,
      });
    } else {
      for (let i = 0; i < size && best !== 0; ++i) {
        read(tri, ids[i]);
        visit(tri, i);
      }
    }
    return ids[index];
  };
}
