import { optimizedViewport } from "./performanceMode";
import { decodeHistory } from "./historyResponse";
import { invoke } from '@tauri-apps/api/core';
import { useAppStore } from '../store/appStore';
import type { PaintResult } from '../types/mesh';

export type PackedPaint = { updatedFaces: Uint32Array; rgba: Uint8Array; hasProjectionPaint: boolean };

// See paint_response. A refined gradient uses its own topology header and
// must pass through unchanged. Label fills often share a single RGBA value.
function decodePaint(bytes: ArrayBuffer, packedCount?: number): PaintResult | PackedPaint | ArrayBuffer {
  if (bytes.byteLength < 8 || new DataView(bytes).getUint32(0, true) !== 0xffffffff) return bytes;
  if (bytes.byteLength % 8) throw new Error('Incomplete colour update');
  const rows = new Uint32Array(bytes);
  const count = rows.length / 2 - 1;
  if (packedCount !== undefined) {
    const updatedFaces = new Uint32Array(count);
    const colors = new Uint32Array(count);
    for (let i=0; i<count; ++i) {
      const id = rows[2+i*2];
      if (id >= packedCount) throw new Error("Invalid paint face");
      updatedFaces[i] = id;
      colors[i] = rows[3+i*2];
    }
    return {updatedFaces, rgba:new Uint8Array(colors.buffer), hasProjectionPaint:rows[1] !== 0};
  }
  const updatedFaces = new Array<number>(count);
  const updatedColors = new Array<number[]>(count);
  let previous = -1;
  let color: number[] = [];
  for (let i = 0; i < count; i++) {
    updatedFaces[i] = rows[2 + i * 2];
    const rgba = rows[3 + i * 2];
    if (rgba !== previous) {
      color = [rgba & 255, (rgba >>> 8) & 255, (rgba >>> 16) & 255, rgba >>> 24];
      previous = rgba;
    }
    updatedColors[i] = color;
  }
  return { updatedFaces, updatedColors, hasProjectionPaint: rows[1] !== 0 };
}

type TabOwnership = { tabId: number | null; epoch: number };
const owners = new WeakMap<object, TabOwnership>();
const reads = new Set(['history_state', 'history_entries', 'get_face_color', 'used_colors', 'paint_source_groups', 'paint_source_faces', 'export_palette_preview', 'texture_mapping_preview', 'set_hidden_labels']);

export function captureTabOwnership(): TabOwnership {
  const state = useAppStore.getState();
  return { tabId: state.activeTabId, epoch: state.tabEpoch };
}

export function isCurrentTabOwnership(owner: TabOwnership): boolean {
  const state = useAppStore.getState();
  return owner.tabId === state.activeTabId && owner.epoch === state.tabEpoch;
}

export function isCurrentTabResult(value: unknown): boolean {
  if (!value || typeof value !== 'object') return true;
  const owner = owners.get(value);
  return !owner || isCurrentTabOwnership(owner);
}

/** Preserve ownership when a consumer enriches an IPC response. */
export function carryTabResult<T extends object>(source: unknown, target: T): T {
  if (source && typeof source === 'object') {
    const owner = owners.get(source);
    if (owner) owners.set(target, owner);
  }
  return target;
}

/** Bind both request and final application to the initiating tab generation. */
export async function invokeTab<T>(command: string, args: Record<string, unknown> = {}, tabId = useAppStore.getState().activeTabId): Promise<T> {
  return invokeOwned<T>(command,args,tabId,false);
}

export function invokeViewportPaint(
  command: "gradient_brush_paint" | "gradient_fill_paint" | "fill_segment_paint",
  args: Record<string, unknown>, tabId: number | null,
) {
  return invokeOwned<PaintResult | PackedPaint | ArrayBuffer>(command,args,tabId,optimizedViewport);
}

async function invokeOwned<T>(command:string, args:Record<string,unknown>, tabId:number|null, packed:boolean):Promise<T> {
  const state = useAppStore.getState();
  const owner = { tabId, epoch: state.tabEpoch };
  if ((state.importBusy || state.saveBusy) && !reads.has(command) && !command.startsWith('export_')) {
    throw new Error('Project operation in progress');
  }
  const count = state.meshData?.faceCount ?? 0;
  const history = optimizedViewport && count >= 4096 && (command === "undo" || command === "redo" || command === "history_jump");
  const raw = await invoke<T>(command, { ...args, ...(history ? {binary:true} : {}), ...(tabId == null ? {} : { tabId }) });
  if (!isCurrentTabOwnership(owner)) throw new Error('Tab changed; stale result discarded');
  let value: T = raw;
  if (raw instanceof ArrayBuffer) {
    if (history) value = decodeHistory(raw,count) as T;
    else if (command.endsWith('_paint')) value = decodePaint(raw, packed ? count : undefined) as T;
  }
  if (value && typeof value === 'object') owners.set(value, owner);
  return value;
}
