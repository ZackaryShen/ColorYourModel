import { useCallback, useEffect, useRef, useState } from "react";
import { projectionViewAxes } from "./components/Viewport/Viewport";
import { useAppStore } from "./store/appStore";
import type { MeshData } from "./types/mesh";

export const modelDialogs = {
  projection: async () => (await import("./components/Projection/ProjectionDialog")).ProjectionDialog,
  reference: async () => (await import("./components/Reference/ReferenceDialog")).ReferenceDialog,
  band: async () => (await import("./components/Reference/BandDialog")).BandDialog,
};

type Kind = keyof typeof modelDialogs;
interface OpenDialog {
  Dialog: Awaited<ReturnType<typeof modelDialogs[Kind]>>;
  tab: number;
  mesh: MeshData;
  axes: ReturnType<typeof projectionViewAxes>;
}

export function useModelDialog() {
  const [projection, setProjection] = useState<OpenDialog | null>(null);
  const projectionOpen = useRef<symbol | null>(null);
  const projectionApplying = useRef(false);

  const closeProjection = useCallback(() => {
    if (!projectionOpen.current) return;
    projectionOpen.current = null;
    setProjection(null);
    useAppStore.setState({ importBusy: false });
  }, []);

  useEffect(() => () => {
    if (!projectionOpen.current) return;
    projectionOpen.current = null;
    useAppStore.setState({ importBusy: false });
  }, []);

  async function openModelDialog(kind: Kind) {
    const state = useAppStore.getState();
    if (projectionOpen.current || !state.activeTabId || !state.meshData || state.isLoading || state.importBusy ||
        state.saveBusy || state.pendingImportPath || state.pendingCloseTabId != null) return;
    const request = Symbol(kind);
    projectionOpen.current = request;
    useAppStore.setState({ importBusy: true });
    try {
      const axes = projectionViewAxes();
      // Import on every open. React.lazy would cache a rejected promise.
      const Dialog = await modelDialogs[kind]();
      if (projectionOpen.current !== request) return;
      const current = useAppStore.getState();
      if (current.activeTabId !== state.activeTabId || current.tabEpoch !== state.tabEpoch ||
          current.meshData !== state.meshData) {
        closeProjection();
        return;
      }
      setProjection({ Dialog, tab: state.activeTabId, mesh: state.meshData, axes });
    } catch {
      if (projectionOpen.current !== request) return;
      closeProjection();
      const current = useAppStore.getState();
      current.setToast(current.language === "zh"
        ? "工具加载失败，请重新打开工具重试。"
        : "Could not load the tool. Open it again to retry.");
    }
  }

  return { projection, projectionOpen, projectionApplying, openModelDialog, closeProjection };
}
