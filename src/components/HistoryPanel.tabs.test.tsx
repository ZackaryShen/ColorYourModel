import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { invoke } from '@tauri-apps/api/core';
import { afterEach, expect, it, vi } from 'vitest';
import { HistoryPanel } from './HistoryPanel';
import { useAppStore } from '../store/appStore';
import type { MeshData } from '../types/mesh';
const api = vi.hoisted(() => ({ historyEntries: vi.fn(), historyJump: vi.fn() }));
vi.mock('../hooks/useTauriCommand', () => ({ useTauriCommand: () => api }));
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));
afterEach(cleanup);
it('removes old-tab history while the new tab timeline is still loading', async () => {
  useAppStore.setState({ activeTabId: 1, tabEpoch: 1, meshData: { tabId: 1 } as MeshData, language: 'en' });
  api.historyEntries.mockResolvedValueOnce({ current: 1, maxDepth: 50, bytes: 100, entries: [{kind:'paint',strokeId:null,faceCount:42,bytes:100}] });
  render(<HistoryPanel/>);
  await act(async () => {});
  expect(screen.getByText('42 faces')).toBeTruthy();
  api.historyEntries.mockImplementationOnce(() => new Promise(() => {}));
  await act(async () => { useAppStore.setState({ activeTabId: 2, tabEpoch: 2, meshData: {tabId:2} as MeshData }); });
  expect(screen.queryByText('42 faces')).toBeNull();
});

it('previews a hovered step without jumping, hides it on exit and skips work in economy mode', async () => {
  useAppStore.setState({ activeTabId: 3, tabEpoch: 8, meshData: { tabId: 3 } as MeshData,
    language: 'en', renderQuality: 'standard' });
  api.historyEntries.mockResolvedValueOnce({ current: 1, maxDepth: 50, bytes: 100,
    entries: [{kind:'paint',strokeId:null,faceCount:42,bytes:100}] });
  vi.mocked(invoke).mockResolvedValue('data:image/png;base64,AA==');
  render(<HistoryPanel/>);
  await screen.findByText('42 faces');
  const row = screen.getAllByRole('option')[0];
  fireEvent.mouseEnter(row);
  await screen.findByRole('img');
  expect(invoke).toHaveBeenCalledWith('history_preview', {tabId:3, current:1, target:0});
  expect(api.historyJump).not.toHaveBeenCalled();
  fireEvent.mouseLeave(row);
  expect(screen.queryByRole('img')).toBeNull();
  act(() => useAppStore.setState({renderQuality: 'economy'}));
  fireEvent.mouseEnter(row);
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 350)); });
  expect(invoke).toHaveBeenCalledTimes(1);
});
