import { act, renderHook } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { useAppStore } from '../store/appStore';
import { useProjectSave } from './useProjectSave';
import { queueHistoryAction } from './useHistory';
import type { MeshData } from '../types/mesh';
const mocks = vi.hoisted(() => ({ save: vi.fn(), export3mf: vi.fn() }));
vi.mock('@tauri-apps/plugin-dialog', () => ({ save: mocks.save }));
vi.mock('./useTauriCommand', () => ({ useTauriCommand: () => ({ export3mf: mocks.export3mf }) }));
beforeEach(() => {
  vi.clearAllMocks();
  useAppStore.setState({ meshData: { plateCount: 1 } as MeshData, projectPath: '/tmp/source.3mf', importSourcePath: null, isLoading: false, importBusy: false, saveBusy: false, activeTabId: 1, tabEpoch: 1, pendingImportPath: null, pendingCloseTabId: null, language: 'en' });
  mocks.export3mf.mockResolvedValue('Exported to /tmp/source.3mf');
});
it('keeps the current path when the backend rejects a multi-plate overwrite', async () => {
  useAppStore.setState({ meshData: { plateCount: 3 } as MeshData });
  mocks.export3mf.mockRejectedValue('Cannot overwrite the source multi-plate project');
  const { result } = renderHook(() => useProjectSave());
  await act(() => result.current.saveProject());
  expect(useAppStore.getState().projectPath).toBe('/tmp/source.3mf');
});
it('can save normally after saving a loaded plate to a different file', async () => {
  useAppStore.setState({ meshData: { plateCount: 3 } as MeshData });
  mocks.save.mockResolvedValue('/tmp/plate.3mf');
  mocks.export3mf.mockResolvedValue('Exported to /tmp/plate.3mf');
  const { result } = renderHook(() => useProjectSave());
  await act(() => result.current.saveProjectAs());
  await act(() => result.current.saveProject());
  expect(mocks.export3mf).toHaveBeenCalledTimes(2);
  expect(mocks.export3mf.mock.calls[1][0]).toBe('/tmp/plate.3mf');
});
it('does not save the old mesh while another import is loading', async () => {
  useAppStore.setState({ isLoading: true });
  const { result } = renderHook(() => useProjectSave());
  await act(() => result.current.saveProject());
  expect(mocks.export3mf).not.toHaveBeenCalled();
});
it('contains save-dialog rejection and leaves the project path unchanged', async () => {
  mocks.save.mockRejectedValue('dialog unavailable');
  const { result } = renderHook(() => useProjectSave());
  await act(() => result.current.saveProjectAs());
  expect(mocks.export3mf).not.toHaveBeenCalled();
  expect(useAppStore.getState().projectPath).toBe('/tmp/source.3mf');
});
it('remembers the actual path returned by the backend', async () => {
  mocks.export3mf.mockResolvedValue('Exported to /tmp/actual.3mf');
  const { result } = renderHook(() => useProjectSave());
  await act(() => result.current.saveProject());
  expect(useAppStore.getState().projectPath).toBe('/tmp/actual.3mf');
});
it('does not save while the import file picker owns the workflow', async () => {
  useAppStore.setState({ importBusy: true });
  const { result } = renderHook(() => useProjectSave());
  await act(() => result.current.saveProject());
  expect(mocks.export3mf).not.toHaveBeenCalled();
});
it('serialises save requests across hook instances', async () => {
  let finish!: (value: string) => void;
  mocks.export3mf.mockImplementationOnce(() => new Promise<string>((resolve) => { finish = resolve; }));
  const one = renderHook(() => useProjectSave());
  const two = renderHook(() => useProjectSave());
  await act(async () => {
    const first = one.result.current.saveProject();
    await two.result.current.saveProject();
    finish('Exported to /tmp/source.3mf');
    await first;
  });
  expect(mocks.export3mf).toHaveBeenCalledTimes(1);
});

it.each(['/tmp/model.3mf.3mf', '/tmp/model.3MF', '/tmp/model-without-extension'])(
  'Save As writes exactly the native-dialog-confirmed path %s', async path => {
    mocks.save.mockResolvedValue(path);
    mocks.export3mf.mockResolvedValue(`Exported to ${path}`);
    const { result } = renderHook(() => useProjectSave());
    await act(() => result.current.saveProjectAs());
    expect(mocks.export3mf.mock.calls[0][0]).toBe(path);
    expect(useAppStore.getState().projectPath).toBe(path);
  }
);

it("uses a distinct CYM copy for the first save and writes there directly afterward", async () => {
  useAppStore.setState({ projectPath: null, importSourcePath: "/tmp/Model.3mf" });
  mocks.save.mockResolvedValue("/tmp/Model.cym.3mf");
  mocks.export3mf.mockResolvedValue("Exported to /tmp/Model.cym.3mf");
  const { result } = renderHook(() => useProjectSave());
  await act(() => result.current.saveProject());
  await act(() => result.current.saveProject());
  expect(mocks.save).toHaveBeenCalledTimes(1);
  expect(mocks.save.mock.calls[0][0].defaultPath).toBe("/tmp/Model.cym.3mf");
  expect(mocks.export3mf.mock.calls).toEqual([
    ["/tmp/Model.cym.3mf", undefined, true], ["/tmp/Model.cym.3mf", undefined, true],
  ]);
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

it("saves after earlier edits have applied and before later edits", async () => {
  const prior = deferred<void>();
  const patchApplied = deferred<void>();
  const exportStarted = deferred<void>();
  const exportResult = deferred<string>();
  const operations: string[] = [];
  const { result } = renderHook(() => useProjectSave());
  mocks.export3mf.mockImplementationOnce(() => {
    operations.push("save");
    expect(useAppStore.getState().saveBusy).toBe(true);
    exportStarted.resolve();
    return exportResult.promise;
  });
  await act(async () => {
    const firstPaint = queueHistoryAction(async () => {
      await prior.promise;
      operations.push("first fill");
    });
    const secondPaint = queueHistoryAction(async () => {
      expect(useAppStore.getState().saveBusy).toBe(false);
      useAppStore.setState({ meshData: { plateCount: 1 } as MeshData });
      operations.push("second fill");
      patchApplied.resolve();
    });
    const save = result.current.saveProject();
    const laterPaint = queueHistoryAction(async () => { operations.push("later fill"); });
    expect(useAppStore.getState().saveBusy).toBe(false);
    expect(mocks.export3mf).not.toHaveBeenCalled();
    prior.resolve();
    await patchApplied.promise;
    await exportStarted.promise;
    expect(operations).toEqual(["first fill", "second fill", "save"]);
    exportResult.resolve("Exported to /tmp/source.3mf");
    await Promise.all([firstPaint, secondPaint, save, laterPaint]);
  });
  expect(operations).toEqual(["first fill", "second fill", "save", "later fill"]);
});

it("can save after an earlier queued edit fails", async () => {
  const { result } = renderHook(() => useProjectSave());
  await act(async () => {
    const edit = queueHistoryAction(async () => { throw new Error("edit failed"); });
    const rejected = expect(edit).rejects.toThrow("edit failed");
    await result.current.saveProject();
    await rejected;
  });
  expect(mocks.export3mf).toHaveBeenCalledTimes(1);
  expect(useAppStore.getState().saveBusy).toBe(false);
});

it("releases the save reservation after canceling Save As", async () => {
  const { result } = renderHook(() => useProjectSave());
  mocks.save.mockResolvedValueOnce(null);
  await act(() => result.current.saveProjectAs());
  expect(mocks.export3mf).not.toHaveBeenCalled();
  expect(useAppStore.getState().saveBusy).toBe(false);
  await act(() => result.current.saveProject());
  expect(mocks.export3mf).toHaveBeenCalledTimes(1);
});

it.each([{ activeTabId: 2 }, { tabEpoch: 2 }])(
  "cancels a queued save when its tab ownership changes %j", async replacement => {
    const prior = deferred<void>();
    const { result } = renderHook(() => useProjectSave());
    await act(async () => {
      const edit = queueHistoryAction(() => prior.promise);
      const save = result.current.saveProjectAs();
      useAppStore.setState(replacement);
      prior.resolve();
      await Promise.all([edit, save]);
    });
    expect(mocks.save).not.toHaveBeenCalled();
    expect(mocks.export3mf).not.toHaveBeenCalled();
    expect(useAppStore.getState().saveBusy).toBe(false);
  },
);

it("ignores a save dialog result after the tab generation changes", async () => {
  const dialog = deferred<string>();
  const opened = deferred<void>();
  mocks.save.mockImplementationOnce(() => {
    opened.resolve();
    return dialog.promise;
  });
  const { result } = renderHook(() => useProjectSave());
  await act(async () => {
    const save = result.current.saveProjectAs();
    await opened.promise;
    useAppStore.setState({ tabEpoch: 2, projectPath: "/tmp/next.3mf" });
    dialog.resolve("/tmp/old.3mf");
    await save;
  });
  expect(mocks.export3mf).not.toHaveBeenCalled();
  expect(useAppStore.getState()).toMatchObject({ projectPath: "/tmp/next.3mf", saveBusy: false });
});

it("does not overwrite another tab's path or status when a save returns late", async () => {
  const exported = deferred<string>();
  const started = deferred<void>();
  mocks.export3mf.mockImplementationOnce(() => {
    started.resolve();
    return exported.promise;
  });
  const { result } = renderHook(() => useProjectSave());
  await act(async () => {
    const save = result.current.saveProject();
    await started.promise;
    useAppStore.setState({ activeTabId: 2, tabEpoch: 2, projectPath: "/tmp/next.3mf", statusMessage: "Next tab" });
    exported.resolve("Exported to /tmp/old.3mf");
    await save;
  });
  expect(useAppStore.getState()).toMatchObject({
    projectPath: "/tmp/next.3mf", statusMessage: "Next tab", saveBusy: false,
  });
});
