import { useEffect } from "react";
import type { BufferGeometry } from "three";
import { useAppStore } from "../../store/appStore";
import { brushBuffers } from "./brushBuffers";
import type { BrushShells } from "./brushShells";

export const brushShells = new WeakMap<BufferGeometry, BrushShells>();

// The pick tree and the shell map share the same original face IDs across
// local subdivision. Build on first use and release when the tool is closed.
export function useBrushShells(geometry: BufferGeometry | null, enabled: boolean, refresh: () => void) {
  useEffect(() => {
    if (!enabled || !geometry) return;
    const faces = useAppStore.getState().meshData?.faces;
    const base = faces && brushBuffers.get(faces)?.base;
    if (!base?.index) return;
    const vertices = base.getAttribute("position").count,
      indices = base.index.array;
    // Budget temporary arrays for corners, buckets, roots and the worker copy.
    if (indices.length * 11 + vertices * 8 > 96 * 1024 * 1024) return;
    let worker: Worker | undefined;
    try {
      worker = new Worker(new URL("./brushShells.worker.ts", import.meta.url), { type: "module" });
      worker.onmessage = ({ data }: MessageEvent<BrushShells>) => {
        worker?.terminate();
        brushShells.set(geometry, data);
        refresh();
      };
      worker.onerror = () => worker?.terminate();
      const copy = new Uint32Array(indices);
      worker.postMessage({ faces: copy, vertices }, [copy.buffer]);
    } catch {
      // The simpler guide stays available when the worker cannot start.
      worker?.terminate();
    }
    return () => {
      if (worker) {
        worker.onmessage = null;
        worker.terminate();
      }
      brushShells.delete(geometry);
    };
  }, [geometry, enabled, refresh]);
}
