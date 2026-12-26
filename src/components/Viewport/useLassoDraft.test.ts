import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useAppStore } from "../../store/appStore";
import type { GradientHit } from "./gradientGesture";
import { useLassoDraft } from "./useLassoDraft";

const point = (faceId: number): GradientHit => ({ faceId, point: [faceId, 0, 0] });

it("can undo a queued lasso click before snapping and clear a pending snap before it returns", async () => {
  let complete!: () => void;
  const returned = new Promise<void>((done) => {
    complete = done;
  });
  const manualRegionAddPoint = vi.fn(async (snapped: GradientHit["point"], faceId: number) => {
    await returned;
    return { vertexIndex: 0, faceId, snapped };
  });
  const { result, unmount } = renderHook(() =>
    useLassoDraft(true, 0.4, { manualRegionAddPoint, finalizeManualRegion: vi.fn() })
  );
  let first!: () => Promise<void>, last!: () => Promise<void>;
  act(() => {
    first = result.current.prepareLassoClick(point(1));
    last = result.current.prepareLassoClick(point(2));
  });
  act(() => useAppStore.getState().undoLassoPoint!());
  await act(async () => {
    await last();
  });
  expect(manualRegionAddPoint).not.toHaveBeenCalled();
  await act(async () => {
    const pending = first();
    useAppStore.getState().clearLassoDraft!();
    complete();
    await pending;
  });
  expect(manualRegionAddPoint).toHaveBeenCalledTimes(1);
  expect(result.current.lassoPoints).toEqual([]);
  expect(useAppStore.getState().undoLassoPoint).toBeNull();
  unmount();
  expect(useAppStore.getState().clearLassoDraft).toBeNull();
});

it("commits remapped snapped vertices and preserves the first click of the next loop", async () => {
  const finalizeManualRegion = vi.fn();
  const manualRegionAddPoint = vi.fn(async (snapped: GradientHit["point"], faceId: number) => ({
    vertexIndex: faceId,
    faceId,
    snapped,
  }));
  const { result, unmount } = renderHook(() =>
    useLassoDraft(true, 0.4, { manualRegionAddPoint, finalizeManualRegion })
  );
  const hits = [point(0), point(1), point(2), point(0), point(4)];
  await act(async () => {
    const clicks = hits.map(result.current.prepareLassoClick);
    hits[1].faceId = 321;
    for (const click of clicks) await click();
  });
  expect(finalizeManualRegion).toHaveBeenCalledWith(
    hits.slice(0, 4).map((h) => h.point),
    [0, 321, 2, 0]
  );
  expect(manualRegionAddPoint).toHaveBeenCalledTimes(5);
  expect(result.current.hasLassoDraft).toBe(true);
  expect(result.current.draft.current.faces).toEqual([4]);
  unmount();
});

function drawLasso() {
  const finalizeManualRegion = vi.fn();
  const manualRegionAddPoint = async (snapped: GradientHit["point"], faceId: number) => ({
    vertexIndex: faceId,
    faceId,
    snapped,
  });
  const { result, unmount } = renderHook(() =>
    useLassoDraft(true, 0.4, { manualRegionAddPoint, finalizeManualRegion })
  );
  return { result, unmount, finalizeManualRegion };
}

it("respects both Enter keys when two loops are queued behind an edit", async () => {
  const { result, unmount, finalizeManualRegion } = drawLasso();
  await act(async () => {
    const jobs = [1, 2, 3, null, 4, 5, 6, null].map((face) =>
      face == null ? result.current.prepareLassoClose() : result.current.prepareLassoClick(point(face))
    );
    for (const job of jobs) await job();
  });
  expect(finalizeManualRegion.mock.calls.map((args) => args[1])).toEqual([[1, 2, 3], [4, 5, 6]]);
  expect(result.current.hasLassoDraft).toBe(false);
  unmount();
});

it("undoing the pending fourth point also cancels its queued Enter", async () => {
  const { result, unmount, finalizeManualRegion } = drawLasso();
  await act(async () => {
    for (const face of [1, 2, 3]) await result.current.prepareLassoClick(point(face))();
  });
  await act(async () => {
    const snap = result.current.prepareLassoClick(point(4))();
    const close = result.current.prepareLassoClose();
    useAppStore.getState().undoLassoPoint!();
    await snap;
    await close();
  });
  expect(finalizeManualRegion).not.toHaveBeenCalled();
  expect(result.current.draft.current.faces).toEqual([1, 2, 3]);
  await act(async () => { await result.current.prepareLassoClose()(); });
  expect(finalizeManualRegion.mock.calls[0][1]).toEqual([1, 2, 3]);
  unmount();
});
