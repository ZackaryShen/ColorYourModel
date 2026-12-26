import { Matrix4, type Quaternion, type Vector3 } from "three";

/** Project the actual silhouette in model units. A rotated bounding box
 * leaves too much space around curved objects and long diagonal parts. */
export function projectedSize(vertices: ArrayLike<number>, center: Vector3, rotation: Quaternion) {
  const m = new Matrix4().makeRotationFromQuaternion(rotation).elements;
  let left = Infinity, right = -Infinity, bottom = Infinity, top = -Infinity;
  for (let i = 0; i < vertices.length; i += 3) {
    const x = vertices[i] - center.x;
    const y = vertices[i + 2] - center.y;
    const z = -vertices[i + 1] - center.z;
    const u = x * m[0] + y * m[1] + z * m[2];
    const v = x * m[4] + y * m[5] + z * m[6];
    left = Math.min(left, u);
    right = Math.max(right, u);
    bottom = Math.min(bottom, v);
    top = Math.max(top, v);
  }
  return {
    width: right - left, height: top - bottom,
    halfWidth: Math.max(-left, right), halfHeight: Math.max(-bottom, top),
  };
}

export function studioZoom(projected: ReturnType<typeof projectedSize>, width: number, height: number) {
  // Aim for 65% on the limiting axis. Bound both sides around the pivot
  // independently to clear the top view controls (46 px plus 6 px gap).
  const target = Math.min(width * .65 / projected.width, height * .65 / projected.height);
  const gizmoInset = projected.halfHeight * target < height / 2 - 166 ? 32 : 124;
  const safeX = Math.max(width * .25, width / 2 - gizmoInset) / projected.halfWidth;
  const safeY = Math.max(height * .2, height / 2 - 52) / projected.halfHeight;
  return Math.min(500, target, safeX, safeY);
}
