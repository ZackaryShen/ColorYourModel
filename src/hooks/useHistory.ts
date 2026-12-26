import { captureTabOwnership, isCurrentTabOwnership, isCurrentTabResult } from "../utils/tabCommand";
import { useCallback } from "react";
import { useAppStore } from "../store/appStore";
import { log } from "../utils/logger";
import type { HistoryResult, HistoryState, PaintResult } from "../types/mesh";

/**
 * Bridge between the backend-owned undo/redo timeline and the React tree.
 *
 * MeshDisplay attaches the live color buffer here. Queue actions apply their
 * patches before the next command runs, including when no viewport is mounted.
 */

type PaintApplier = (faces: number[], colors: number[][]) => void;
type HistoryAction = () => Promise<void>;
type HistoryScheduler = (action: HistoryAction) => Promise<void>;

let paintApplier: PaintApplier | null = null;
let scheduler: HistoryScheduler | null = null;
let queuedActions = Promise.resolve();
// Guards the IPC round-trip so a held Ctrl key (auto-repeat keydown) or a
// double-click can't stack undo/redo commands against the backend.
let draining = false;

export function registerHistoryPaintApplier(fn: PaintApplier) {
  paintApplier = fn;
  return () => {
    if (paintApplier === fn) paintApplier = null;
  };
}

/** History and paint must apply in the same order in Rust and the viewport. */
export function registerHistoryScheduler(schedule: HistoryScheduler) {
  scheduler = schedule;
  return () => {
    if (scheduler === schedule) scheduler = null;
  };
}

export function queueHistoryAction(action: HistoryAction): Promise<void> {
  const previous = queuedActions;
  const run = () => previous.then(action);
  const completion = scheduler ? scheduler(run) : run();
  // A cancelled viewport queue can resolve its pending actions before its
  // in-flight action finishes. Keep that action in order across unmounts.
  queuedActions = Promise.allSettled([previous, completion]).then(() => undefined);
  return completion;
}

function applyFaceColorPatch(faces: number[], colors: number[][]) {
  if (paintApplier) paintApplier(faces, colors);
  else useAppStore.getState().applyFaceColors(faces, colors);
}

export function applyQueuedPaintResult(result: PaintResult) {
  if (!isCurrentTabResult(result) || result.updatedFaces.length === 0) return;
  applyFaceColorPatch(result.updatedFaces, result.updatedColors);
  const state = useAppStore.getState();
  state.syncProjectionOwnership(result.hasProjectionPaint);
  state.markHistoryDirty();
}

export function applyHistoryResult(r: HistoryResult | null) {
  if (!r || !isCurrentTabResult(r)) return;
  const state = useAppStore.getState();
  state.setHistoryFlags(r.canUndo, r.canRedo);
  if (!r.applied) return;
  state.syncProjectionOwnership(r.hasProjectionPaint);
  state.restoreHistoryGradient(r.gradientContext, r.hasGradientPaint);
  if (r.full) {
    if (r.segmentLabels && r.segments && r.faceColors) {
      state.updateSegmentLabels(r.segmentLabels, r.segments, r.faceColors);
    }
  } else {
    const colors = r.faces.map((_, i) => r.colors.slice(i * 4, i * 4 + 4));
    applyFaceColorPatch(r.faces, colors);
  }
}

export interface UndoRedoCommands {
  undo: () => Promise<HistoryResult | null>;
  redo: () => Promise<HistoryResult | null>;
  historyState: () => Promise<HistoryState | null>;
}

/**
 * Exposes guarded `undo`/`redo` plus the live `canUndo`/`canRedo` flags.
 *
 * `cmds` is the set of raw IPC wrappers from `useTauriCommand`; passing them in
 * (rather than calling the hook internally) lets both `MeshDisplay` and the
 * `Toolbar` share one subscription without mounting a second `useMesh`.
 */
export function useUndoRedo(cmds: UndoRedoCommands) {
  const canUndo = useAppStore((s) => s.canUndo);
  const canRedo = useAppStore((s) => s.canRedo);

  const run = useCallback(
    async (fn: () => Promise<HistoryResult | null>) => {
      if (draining) return;
      draining = true;
      const owner = captureTabOwnership();
      try {
        await queueHistoryAction(async () => {
          if (!isCurrentTabOwnership(owner)) return;
          const res = await fn();
          if (isCurrentTabOwnership(owner)) applyHistoryResult(res);
        });
      } catch (e) {
        log.error("useUndoRedo", "history operation failed", { error: String(e) });
      } finally {
        draining = false;
      }
    },
    [cmds.undo, cmds.redo]
  );

  const refresh = useCallback(async () => {
    const s = await cmds.historyState();
    if (s && isCurrentTabResult(s)) useAppStore.getState().setHistoryFlags(s.canUndo, s.canRedo);
  }, [cmds.historyState]);

  return {
    canUndo,
    canRedo,
    undo: () => run(cmds.undo),
    redo: () => run(cmds.redo),
    refresh,
  };
}
