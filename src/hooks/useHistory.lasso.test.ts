import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useAppStore } from "../store/appStore";
import { registerHistoryScheduler, useUndoRedo } from "./useHistory";

it("header undo consumes a pending lasso point before plate history and disables redo until the loop closes", async () => {
  const pop = vi.fn();
  useAppStore.setState({ activeTool: "lasso", canUndo: false, canRedo: true, undoLassoPoint: pop });
  const commands = { undo: vi.fn(async () => null), redo: vi.fn(async () => null), historyState: vi.fn(async () => null) };
  const { result } = renderHook(() => useUndoRedo(commands));
  expect(result.current.canUndo).toBe(true);
  expect(result.current.canRedo).toBe(false);
  await act(() => result.current.undo());
  expect(pop).toHaveBeenCalledTimes(1);
  expect(commands.undo).not.toHaveBeenCalled();
  await act(() => result.current.redo());
  expect(commands.redo).not.toHaveBeenCalled();
  act(() => useAppStore.setState({ undoLassoPoint: null }));
  expect(result.current.canUndo).toBe(false);
  expect(result.current.canRedo).toBe(true);
});

it("preserves two independent undo shortcuts during slow IPC", async () => {
  let next!: () => void;
  const gate = new Promise<void>(resolve => { next = resolve; });
  const commands = { undo: vi.fn(async () => { await gate; return null; }), redo: vi.fn(), historyState: vi.fn() };
  const { result } = renderHook(() => useUndoRedo(commands));
  const { createSerialPaintQueue } = await import("../components/Viewport/paintQueue");
  const q = createSerialPaintQueue<() => Promise<void>>(async act => act());
  const off = registerHistoryScheduler(action => q.enqueueAction(action));
  try {
    const first = result.current.undo();
    const second = result.current.undo();
    expect(commands.undo).toHaveBeenCalledTimes(1);
    next();
    await Promise.all([first,second]);
    expect(commands.undo).toHaveBeenCalledTimes(2);
  } finally { off(); }
});
