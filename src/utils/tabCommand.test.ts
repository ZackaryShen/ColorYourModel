import { beforeEach, expect, it, vi } from 'vitest';
import { useAppStore } from '../store/appStore';
import { invokeTab, isCurrentTabResult } from './tabCommand';
import type { PaintResult } from '../types/mesh';
const api = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock('@tauri-apps/api/core', () => api);
beforeEach(() => { vi.clearAllMocks(); useAppStore.setState({ activeTabId: 1, tabEpoch: 0, importBusy: false, saveBusy: false }); });
it('decodes packed colour updates and preserves ownership without intercepting subdivision data', async () => {
  api.invoke.mockResolvedValue(new Uint32Array([0xffffffff, 1, 31, 0xff030201, 400, 0xff030201, 7, 0xef060504]).buffer);
  const result = await invokeTab<PaintResult>('brush_paint');
  expect(result.updatedFaces).toEqual([31, 400, 7]);
  expect(result.updatedColors).toEqual([[1,2,3,255], [1,2,3,255], [4,5,6,239]]);
  expect(result.hasProjectionPaint).toBe(true);
  const refined = new Uint32Array([2, 3, 1, 1, 1]).buffer;
  api.invoke.mockResolvedValue(refined);
  expect(await invokeTab('gradient_brush_paint')).toBe(refined);
  useAppStore.setState({ activeTabId: 2 });
  expect(isCurrentTabResult(result)).toBe(false);
});
it('sends the initiating tab id', async () => {
  api.invoke.mockResolvedValue('ok');
  expect(await invokeTab('undo')).toBe('ok');
  expect(api.invoke).toHaveBeenCalledWith('undo', { tabId: 1 });
});
it('rejects an old response after the user switched tabs', async () => {
  let finish!: (v: string) => void;
  api.invoke.mockImplementation(() => new Promise(r => { finish = r; }));
  const result = invokeTab('brush_paint', { faceId: 3 });
  useAppStore.setState({ activeTabId: 2 });
  finish('old result');
  await expect(result).rejects.toThrow('stale result');
});

it('checks result ownership at application time after another microtask switches tabs', async () => {
  let finish!: (v: { faces: number[] }) => void;
  api.invoke.mockImplementation(() => new Promise(r => { finish = r; }));
  const { isCurrentTabResult } = await import('./tabCommand');
  const applied: number[][] = [];
  const pending = (async () => {
    const result = await invokeTab<{ faces: number[] }>('brush_paint');
    if (isCurrentTabResult(result)) applied.push(result.faces);
  })();
  finish({ faces: [9] });
  queueMicrotask(() => useAppStore.setState({ activeTabId: 2 }));
  await pending;
  expect(applied).toEqual([]);
});

it('does not revive an old response after leaving and returning to the same stable tab', async () => {
  api.invoke.mockResolvedValue({ faces: [9] });
  const { isCurrentTabResult } = await import('./tabCommand');
  const result = await invokeTab('brush_paint');
  useAppStore.setState({ tabEpoch: 1 });
  expect(isCurrentTabResult(result)).toBe(false);
});

it('carries ownership when a tool adds routing fields to an IPC result', async () => {
  api.invoke.mockResolvedValue({ faces: [9] });
  const { carryTabResult, isCurrentTabResult } = await import('./tabCommand');
  const result = await invokeTab<{ faces: number[] }>('brush_paint');
  const outcome = carryTabResult(result, { ...result, routing: 'segment' });
  useAppStore.setState({ activeTabId: 2 });
  expect(isCurrentTabResult(outcome)).toBe(false);
});

it("keeps large gradient colours packed and rejects malformed IDs before applying them", async () => {
  const { invokeViewportPaint } = await import("./tabCommand");
  const old = useAppStore.getState().meshData;
  useAppStore.setState({meshData:{faceCount:1879325} as NonNullable<typeof old>});
  try {
    api.invoke.mockResolvedValueOnce(new Uint32Array([0xffffffff,1,31,0xff030201,400,0xfe060504]).buffer);
    const res = await invokeViewportPaint("gradient_brush_paint", {}, 1);
    expect(res).toEqual({updatedFaces:new Uint32Array([31,400]), rgba:new Uint8Array([1,2,3,255,4,5,6,254]), hasProjectionPaint:true});
    api.invoke.mockResolvedValueOnce(new Uint32Array([0xffffffff,1,1879325,0xff030201]).buffer);
    await expect(invokeViewportPaint("gradient_fill_paint", {}, 1)).rejects.toThrow("Invalid paint face");
    const refined = new Uint32Array([1879325,10,1,1,1]).buffer;
    api.invoke.mockResolvedValueOnce(refined);
    expect(await invokeViewportPaint("gradient_brush_paint", {}, 1)).toBe(refined);
  } finally { useAppStore.setState({meshData:old}); }
});
