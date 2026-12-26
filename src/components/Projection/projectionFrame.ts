import { MathUtils, Vector2, Vector3, type OrthographicCamera } from "three";
import type { Params } from "./projection";

export function projectionFrame(
  camera: OrthographicCamera, params: Params, aspect: number, width: number, height: number,
) {
  const project = (point: Vector3) => {
    point.project(camera);
    return new Vector2(((point.x + 1) * width) / 2, ((1 - point.y) * height) / 2);
  };
  const anchor = new Vector3(...params.anchor);
  const center = project(anchor.clone());
  const a = MathUtils.degToRad(params.rotationDeg);
  const right = new Vector3(...params.right);
  const up = new Vector3(...params.up);
  const x = project(anchor.clone()
    .addScaledVector(right, Math.cos(a) * params.widthMm / 2)
    .addScaledVector(up, Math.sin(a) * params.widthMm / 2)).sub(center);
  const y = project(anchor.clone()
    .addScaledVector(up, Math.cos(a) * params.widthMm / (2 * aspect))
    .addScaledVector(right, -Math.sin(a) * params.widthMm / (2 * aspect))).sub(center);
  const corners = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([i, j]) =>
    center.clone().addScaledVector(x, i).addScaledVector(y, j));
  const top = center.clone().add(y);
  const knob = top.clone().addScaledVector(y.clone().normalize(), 28);
  return { center, x, y, aspect, corners, top, knob };
}

type Frame = ReturnType<typeof projectionFrame>;
export function hitFrame(frame: Frame, point: Vector2) {
  const { center, corners, x, y, knob } = frame;
  if (knob.distanceToSquared(point) <= 14 ** 2) return { mode: "rotate" } as const;
  const corner = corners.find(c => c.distanceToSquared(point) <= 12 ** 2);
  const p = point.clone().sub(center);
  if (corner && p.lengthSq() > 6 ** 2) return { mode: "scale", handle: corner.clone().sub(center) } as const;
  const area = Math.abs(x.cross(y));
  if (area > 0 && Math.abs(x.cross(p)) <= area && Math.abs(y.cross(p)) <= area)
    return { mode: "move" } as const;
}

// Undo the orthographic foreshortening before measuring a turn. Near edge-on
// there's no stable inverse, so use the pointer's screen angle instead.
export function rotationDelta({ x, y, center, aspect }: Frame, from: Vector2, to: Vector2) {
  const local = (v: Vector2) => {
    const p = v.clone().sub(center);
    return Math.abs(x.cross(y)) < 1 ? new Vector2(p.x, -p.y)
      : new Vector2(p.cross(y), x.cross(p) / aspect);
  };
  const a = local(from), b = local(to);
  return MathUtils.radToDeg(Math.atan2(a.cross(b), a.dot(b)));
}
