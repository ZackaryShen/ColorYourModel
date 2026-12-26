import { isCurrentTabResult } from "../../utils/tabCommand";
import { PaintTool } from "../../types/mesh";
import { useMemo } from "react";
import { useTauriCommand } from "../../hooks/useTauriCommand";
import { useAppStore } from "../../store/appStore";
import { DEFAULT_FACE_COLOR_RGBA } from "../../utils/replaceColour";
import { useRegionCopy } from "../SegmentsPanel/regionCopy";

export function PartitionEntry() {
  const copy = useRegionCopy();
  const mesh = useAppStore(s => s.meshData);
  const hasRegions = useAppStore(s => s.segments.length > 0);
  // An unsaved, freshly imported plate is already dirty. Its history and actual
  // surface colours distinguish an untouched mesh from existing paint.
  const edited = useAppStore(s => s.canUndo || s.canRedo);
  const seedEditorOpen = useAppStore(s => s.activeTool === "seed");
  const busy = useAppStore(s => s.isLoading || s.importBusy || s.saveBusy || !!s.pendingImportPath || s.pendingCloseTabId != null);
  const { fuseSegmentation } = useTauriCommand();
  const blank = useMemo(() => {
    if (!mesh || !mesh.faceCount || mesh.texturePainting || mesh.engineeringState === "restored" ||
        mesh.hasProjectionPaint || mesh.hasGradientPaint || edited || hasRegions) return false;
    // Plain GLB/PLY may already carry vertex colours without an engineering or texture part.
    for (let i = 0; i < mesh.faceColors.length; i++) {
      if (mesh.faceColors[i] !== DEFAULT_FACE_COLOR_RGBA[i % 4]) return false;
    }
    return true;
  }, [mesh, edited, hasRegions]);
  async function startPartition() {
    const tool = useAppStore.getState().activeTool;
    try {
      const result = await fuseSegmentation();
      const state = useAppStore.getState();
      if (isCurrentTabResult(result) && result.segments.length && state.activeTool === tool) {
        state.setActiveTool(PaintTool.Fill);
      }
    } catch {
      // The command reports the failure; this plate stays ready for retry.
    }
  }
  if (!blank || seedEditorOpen || busy) return null;
  return (
    <div className="region-start">
      <span><strong>{copy.generate}</strong><small>{copy.generateHint}</small></span>
      <button type="button" onClick={() => void startPartition()}>
        {copy.fuse}
      </button>
    </div>
  );
}
