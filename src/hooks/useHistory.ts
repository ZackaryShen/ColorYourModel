import { isCurrentTabResult } from "../utils/tabCommand";
import { useCallback } from "react";
import { useAppStore } from "../store/appStore";
import { log } from "../utils/logger";
import type { HistoryResult, HistoryState } from "../types/mesh";

/**
 * Bridge between the backend-owned undo/redo timeline and the React tree.
 *
 * The live `updateFaceColors` (and therefore the GPU color buffer) lives inside
 * the single `useMesh` instance that `MeshDisplay` mounts. The toolbar buttons
 * and the global keyboard handler also need to apply a `HistoryResult`, but they
 * cannot hold that instance. So `MeshDisplay` registers `applyHistory` here once,
 * and anyone with a `HistoryResult` calls `applyHistoryResult` to run it through
 * the real mesh.
 */

type Applier = (r: HistoryResult | null) => void;
type HistoryAction = () => Promise<void>;
type HistoryScheduler = (action: HistoryAction) => Promise<void>;

let applier: Applier | null = null;
let scheduler: HistoryScheduler | null = null;

export function setHistoryApplier(fn: Applier | null) {
  applier = fn;
}

/** History and paint must apply in the same order in Rust and the viewport. */
export function registerHistoryScheduler(schedule: HistoryScheduler) {
  scheduler = schedule;
  return () => {
    if (scheduler === schedule) scheduler = null;
  };
}

export function queueHistoryAction(action: HistoryAction): Promise<void> {
  return scheduler ? scheduler(action) : action();
}

export function applyHistoryResult(r: HistoryResult | null) {
  if (applier && isCurrentTabResult(r)) applier(r);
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
  const lassoUndo = useAppStore(s => s.activeTool === "lasso" ? s.undoLassoPoint : null);

  const run = useCallback(
    async (fn: () => Promise<HistoryResult | null>, status: "history.undone" | "history.redone") => {
      try {
        await queueHistoryAction(async () => {
          const res = await fn();
          applyHistoryResult(res);
          if (res?.applied && isCurrentTabResult(res)) useAppStore.getState().setStatusMessage(status);
        });
      } catch (e) {
        log.error("useUndoRedo", "history operation failed", { error: String(e) });
      }
    },
    []
  );

  const refresh = useCallback(async () => {
    const s = await cmds.historyState();
    if (s && isCurrentTabResult(s)) useAppStore.getState().setHistoryFlags(s.canUndo, s.canRedo);
  }, [cmds.historyState]);

  return {
    hasLassoDraft: !!lassoUndo,
    canUndo: !!lassoUndo || canUndo,
    canRedo: !lassoUndo && canRedo,
    undo: async () => { if (lassoUndo) lassoUndo(); else await run(cmds.undo, "history.undone"); },
    redo: async () => { if (!lassoUndo) await run(cmds.redo, "history.redone"); },
    refresh,
  };
}
