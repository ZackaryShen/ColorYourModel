import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { Vector3 } from "three";
import type { useTauriCommand } from "../../hooks/useTauriCommand";
import { useT } from "../../i18n";
import { useAppStore } from "../../store/appStore";
import type { GradientHit } from "./gradientGesture";

type Commands = Pick<ReturnType<typeof useTauriCommand>, "manualRegionAddPoint" | "finalizeManualRegion">;

function last<T>(items: T[]) {
  return items[items.length - 1];
}

export function useLassoDraft(
  active: boolean,
  closeThreshold: number,
  { manualRegionAddPoint, finalizeManualRegion }: Commands
) {
  const t = useT();
  const setStatus = useAppStore((s) => s.setStatusMessage);
  const [lassoPoints, setPoints] = useState<Vector3[]>([]);
  const [lassoPreview, setLassoPreview] = useState<Vector3 | null>(null);
  const [lassoClosing, setLassoClosing] = useState(false);
  const [lassoSnap, setLassoSnap] = useState<Vector3 | null>(null);
  const lassoSnapRef = useRef<Vector3 | null>(null);
  const draft = useRef({ points: [] as Vector3[], faces: [] as number[] });
  // A click can be waiting for a preceding brush split or its own snap.
  // Keep it undoable before either IPC response arrives.
  const pending = useRef<GradientHit[]>([]);
  const snappedTip = useRef<GradientHit | null>(null);
  const [waiting, setWaiting] = useState(false);

  const clearLoop = useCallback(() => {
    snappedTip.current = null;
    draft.current = { points: [], faces: [] };
    setPoints(draft.current.points);
    setLassoPreview(null);
    setLassoClosing(false);
    setLassoSnap(null);
    lassoSnapRef.current = null;
  }, []);
  const clearLasso = useCallback(() => {
    pending.current = [];
    setWaiting(false);
    clearLoop();
  }, [clearLoop]);
  useLayoutEffect(() => {
    useAppStore.setState({ clearLassoDraft: clearLasso });
    return () => {
      pending.current = [];
      if (useAppStore.getState().clearLassoDraft === clearLasso) useAppStore.setState({ clearLassoDraft: null });
    };
  }, [clearLasso]);

  const popLassoPoint = useCallback(() => {
    const { points, faces } = draft.current;
    if (pending.current.pop()) setWaiting(pending.current.length > 0);
    else if (points.length) {
      snappedTip.current = null;
      draft.current.points = points.slice(0, -1);
      faces.pop();
      setPoints(draft.current.points);
    } else return;
    setLassoClosing(false);
    const left = draft.current.points.length + pending.current.length;
    setStatus(t("lasso.undoPoint") + (left ? t("lasso.pointsLeft", left) : ""));
  }, [setStatus, t]);

  const hasLassoDraft = active && (waiting || lassoPoints.length > 0);
  useLayoutEffect(() => {
    if (!hasLassoDraft) return;
    useAppStore.setState({ undoLassoPoint: popLassoPoint });
    return () => {
      useAppStore.setState({ undoLassoPoint: null });
    };
  }, [hasLassoDraft, popLassoPoint]);

  const finalizeLasso = useCallback(async () => {
    const { points, faces } = draft.current;
    if (points.length < 3) {
      setStatus(t("lasso.need3"));
      return;
    }
    // Later clicks already in the serial queue belong to the next loop.
    clearLoop();
    await finalizeManualRegion(
      points.map((p) => [p.x, p.y, p.z]),
      faces
    );
  }, [clearLoop, finalizeManualRegion, setStatus, t]);

  // Enter closes exactly the path visible at the time of the keypress.
  // A removed tip must not silently convert a quadrilateral to a triangle.
  const prepareLassoClose = useCallback(() => {
    const click = last(pending.current);
    const point = last(draft.current.points);
    return async () => {
      if (click ? click !== snappedTip.current : point !== last(draft.current.points)) return;
      await finalizeLasso();
    };
  }, [finalizeLasso]);

  const prepareLassoClick = useCallback(
    (hit: GradientHit) => {
      pending.current.push(hit);
      setWaiting(true);
      return async () => {
        if (!pending.current.includes(hit)) return;
        const result = await manualRegionAddPoint(hit.point, hit.faceId);
        const index = pending.current.indexOf(hit);
        if (index === -1) return;
        pending.current.splice(index, 1);
        setWaiting(pending.current.length > 0);
        if (!result) return;
        snappedTip.current = hit;
        const snapped = new Vector3(...result.snapped);
        const { points, faces } = draft.current;
        // Include the closing click, even for a three-point triangle.
        const next = [...points, snapped];
        faces.push(hit.faceId);
        draft.current.points = next;
        setPoints(next);
        if (points.length >= 2 && snapped.distanceTo(points[0]) < closeThreshold) {
          await finalizeLasso();
          return;
        }
        setStatus(t("lasso.selected", next.length) + (next.length >= 2 ? t("lasso.closeOrEnter") : ""));
      };
    },
    [closeThreshold, finalizeLasso, manualRegionAddPoint, setStatus, t]
  );

  return {
    draft,
    lassoPoints,
    lassoPreview,
    lassoClosing,
    lassoSnap,
    lassoSnapRef,
    setLassoPreview,
    setLassoClosing,
    setLassoSnap,
    hasLassoDraft,
    popLassoPoint,
    clearLasso,
    prepareLassoClose,
    prepareLassoClick,
  };
}
