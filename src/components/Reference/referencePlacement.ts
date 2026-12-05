import type { VisionPatch, VisionPoint as Point } from "./vision";
import { circle, isSimple, transfer } from "./referenceGeometry";
import type { LockedView } from "./ReferenceViewport";

export type Side = VisionPatch["side"];
export interface Candidate {
  source: VisionPatch;
  target: Point | null;
  contour: Point[];
  accepted: boolean;
  excluded: Set<number>;
  includeGlobe?: boolean;
  faceIndices: number[];
  inner: Point[];
}
export type EyeEvidence = {
  semantic: string;
  center: [number, number, number];
  confidence: number;
  faceIndices: number[];
};
const distance = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1]);
export const validSource = (p: VisionPatch) =>
  isSimple(p.contour) && p.referenceAnchor !== null;

export function seedCandidates(
  patches: VisionPatch[],
  evidence: EyeEvidence[],
  view: LockedView,
  allowGeometryAnchor = true,
): Candidate[] {
  const eyes = evidence
    .filter((e) => e.semantic === "globe" && e.confidence >= 0.6)
    .map((eye) => ({ eye, uv: view.project(eye.center) }))
    .filter(({ eye, uv }) => {
      const face = view.pickFace(uv);
      return face !== null && eye.faceIndices.includes(face);
    });
  const pairs = eyes.flatMap((right, i) =>
    eyes.slice(i + 1).flatMap((left) => {
      const dx = Math.abs(left.uv[0] - right.uv[0]),
        dy = Math.abs(left.uv[1] - right.uv[1]);
      // For a near-frontal pair, vertical separation must be small relative to eye spacing.
      return dx > 0.025 && dy < dx * 0.35
        ? [[right, left].sort((a, b) => a.uv[0] - b.uv[0])]
        : [];
    }),
  );
  const visualLeft = patches.find((p) => p.side === "left")?.targetAnchor;
  const visualRight = patches.find((p) => p.side === "right")?.targetAnchor;
  const horizontalGap = visualLeft && visualRight ? visualLeft[0] - visualRight[0] : 0;
  const hasVisualPair = visualLeft != null && visualRight != null;
  const conflictingLayout = hasVisualPair &&
    (horizontalGap <= 0.025 || Math.abs(visualLeft[1] - visualRight[1]) >= horizontalGap * 0.5);
  const coherentVisualPair = hasVisualPair && !conflictingLayout &&
    view.pickFace(visualLeft) !== null && view.pickFace(visualRight) !== null;
  const visualSpacing = coherentVisualPair ? distance(visualLeft, visualRight) : 0;
  return patches.map((source) => {
    const eye =
      pairs.length === 1 ? pairs[0][source.side === "left" ? 1 : 0] : undefined;
    let target = source.targetAnchor;
    if (target && view.pickFace(target) === null) target = null;
    let matched = eye;
    if (source.targetAnchor) {
      matched = eyes
        .filter(({ uv }) => distance(uv, source.targetAnchor!) < 0.04)
        .sort(
          (a, b) =>
            distance(a.uv, source.targetAnchor!) -
            distance(b.uv, source.targetAnchor!),
        )[0];
      // Standalone geometry can identify forehead bumps on smooth panda meshes.
      // Use compatible hits for eyeball exclusion without overriding a visible pair.
      if (!coherentVisualPair && eye && distance(eye.uv, source.targetAnchor) > 0.09)
        target = null;
    } else if (eye && allowGeometryAnchor) target = eye.uv;
    if (conflictingLayout || (visualSpacing && target && !matched &&
        view.hasEyeRelief?.(target, visualSpacing) === false)) target = null;
    return {
      source,
      target,
      contour: [],
      faceIndices: [],
      inner: [],
      accepted: validSource(source),
      excluded: new Set(target ? (matched?.eye.faceIndices ?? []) : []),
    };
  });
}

export function placePair(items: Candidate[], aspect: number): Candidate[] {
  const [a, b] = items;
  if (
    !a?.target ||
    !b?.target ||
    !a.source.referenceAnchor ||
    !b.source.referenceAnchor
  )
    return items;
  const dx = b.source.referenceAnchor[0] - a.source.referenceAnchor[0];
  const dy =
    (b.source.referenceAnchor[1] - a.source.referenceAnchor[1]) / aspect;
  const sourceGap = Math.hypot(dx, dy),
    targetGap = distance(a.target, b.target);
  if (sourceGap < 0.005 || targetGap < 0.005) return items;
  const angle =
    Math.atan2(b.target[1] - a.target[1], b.target[0] - a.target[0]) -
    Math.atan2(dy, dx);
  return items.map((c) => {
    if (!validSource(c.source) || c.contour.length) return c;
    const map = (points: Point[]) =>
      transfer(
        points,
        c.source.referenceAnchor!,
        c.target!,
        targetGap / sourceGap,
        aspect,
        angle,
      );
    return {
      ...c,
      contour: map(c.source.contour),
      inner: map(c.source.innerContour ?? []),
    };
  });
}

export function placeWithTip(c: Candidate, tip: Point, aspect: number) {
  const origin = c.source.referenceAnchor!;
  const delta = (p: Point): Point => [
    p[0] - origin[0],
    (p[1] - origin[1]) / aspect,
  ];
  const far = c.source.contour
    .map(delta)
    .reduce((best, p) => (Math.hypot(...best) > Math.hypot(...p) ? best : p));
  const to: Point = [tip[0] - c.target![0], tip[1] - c.target![1]];
  const scale = Math.hypot(...to) / Math.hypot(...far);
  const angle = Math.atan2(to[1], to[0]) - Math.atan2(far[1], far[0]);
  const map = (points: Point[]) =>
    transfer(points, origin, c.target!, scale, aspect, angle);
  return {
    ...c,
    contour: map(c.source.contour),
    inner: map(c.source.innerContour ?? []),
  };
}

export function selectCandidates(
  items: Candidate[],
  view: LockedView,
): Candidate[] {
  return items.map((c) => {
    if (!c.target || !c.contour.length) return c;
    const extent = Math.min(...c.contour.map((p) => distance(p, c.target!)));
    const radius = c.includeGlobe || c.inner.length
      ? 0
      : (view.globeRadius?.(c.target, extent) ?? 0);
    const inner = radius ? circle(c.target, radius) : c.inner;
    return {
      ...c,
      inner,
      faceIndices: view.select(c.contour, c.excluded, c.target, inner, c.includeGlobe),
    };
  });
}


// Only the initial suggestion may fit an existing mesh island. Hand-drawn
// boundaries and subsequent edits always select the user's exact contour.
export async function fitInitialMarkings(
  items: Candidate[], view: LockedView, aspect: number, active = () => true,
): Promise<Candidate[]> {
  if (!view.fitMarking || items.length !== 2) return items;
  const left = items.find(c => c.source.side === "left")?.source.targetAnchor;
  const right = items.find(c => c.source.side === "right")?.source.targetAnchor;
  if (!left || !right || left[0] - right[0] < 0.025 ||
      Math.abs(left[1] - right[1]) >= (left[0] - right[0]) * 0.5 ||
      view.pickFace(left) === null || view.pickFace(right) === null) return items;
  const provisional = items.some(c => !c.target);
  const placed = provisional ? selectCandidates(placePair(items.map(c => ({
    ...c, target: c.target ?? c.source.targetAnchor,
  })), aspect), view) : items;
  const fitted: (Candidate | null)[] = [];
  for (const c of placed) {
    if (!active()) return items;
    const fit = c.target && c.contour.length
      ? await view.fitMarking(c.contour, c.faceIndices, c.target, c.excluded, c.inner, active)
      : null;
    fitted.push(fit ? { ...c, ...fit } : null);
  }
  // Both independent islands must corroborate a pair rejected by the relief test.
  if (provisional && fitted.some(c => !c)) return items;
  if (fitted[0] && fitted[1]) {
    const first = new Set(fitted[0].faceIndices);
    if (fitted[1].faceIndices.some(face => first.has(face))) return items;
  }
  return fitted.map((c, i) => c ?? items[i]);
}
