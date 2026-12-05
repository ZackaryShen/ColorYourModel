import { TabBar } from "./components/TabBar";
import { useEffect, useRef, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { ProjectionDialog } from "./components/Projection/ProjectionDialog";
import { ReferenceDialog } from "./components/Reference/ReferenceDialog";
import { BandDialog } from "./components/Reference/BandDialog";
import type { MeshData } from "./types/mesh";
import { projectionViewAxes, Viewport } from "./components/Viewport/Viewport";
import { Toolbar } from "./components/Toolbar/Toolbar";
import { ColorPanel } from "./components/ColorPanel/ColorPanel";
import { SegmentsPanel } from "./components/SegmentsPanel/SegmentsPanel";
import { BrushSettings } from "./components/BrushSettings/BrushSettings";
import { StatusBar } from "./components/StatusBar/StatusBar";
import { MenuBar } from "./components/MenuBar";
import { DebugLogViewer } from "./components/DebugLogViewer";
import { ExitConfirmDialog } from "./components/ExitConfirmDialog";
import { ImportErrorDialog } from "./components/ImportErrorDialog";
import { PreferencesDialog } from "./components/PreferencesDialog/PreferencesDialog";
import { HistoryPanel } from "./components/HistoryPanel";
import { DropOverlay } from "./components/DropOverlay";
import { DropReplaceDialog } from "./components/DropReplaceDialog";
import { UpdateDialog } from "./components/UpdateDialog/UpdateDialog";
import { useAutoUpdateCheck } from "./hooks/useAutoUpdateCheck";
import { useDropImport } from "./hooks/useDropImport";
import { useImportStl } from "./hooks/useImportStl";
import { useTextureImport } from "./hooks/useTextureImport";
import { TexturePreviewDialog } from "./components/TexturePreview/TexturePreviewDialog";
import { useAppStore } from "./store/appStore";
import { useT } from "./i18n";

function App() {
  const activeTabId = useAppStore(s => s.activeTabId);
  const theme = useAppStore((s) => s.theme);
  const language = useAppStore((s) => s.language);
  // GUI audit 2026-10-02 (B14): the brush controls do nothing without a mesh;
  // showing them on the empty state invited dead-slider fiddling.
  const hasMesh = useAppStore((s) => s.meshData !== null);
  const historyPanelOpen = useAppStore((s) => s.historyPanelOpen);
  // Issue #21: drag a file onto any part of the window to import it.
  // The drop shares the 📂 pipeline (importFromPath); a drop that would
  // replace a loaded model first asks, like the exit confirm does.
  const textureImport = useTextureImport();
  const { importStl, importFromPath, importGeometry, pendingReplacePath, confirmReplace, cancelReplace } =
    useImportStl(textureImport.open);
  const { dragOver } = useDropImport(importFromPath);
  const [confirmExit, setConfirmExit] = useState(false);
  const [projection, setProjection] = useState<{
    kind: "projection" | "reference" | "band";
    tab: number;
    mesh: MeshData;
    axes: ReturnType<typeof projectionViewAxes>;
  } | null>(null);
  const projectionOpen = useRef(false);
  const projectionApplying = useRef(false);
  const openModelDialog = (kind: "projection" | "reference" | "band") => {
    const state = useAppStore.getState();
    if (!state.activeTabId || !state.meshData || state.isLoading || state.importBusy ||
        state.saveBusy || state.pendingImportPath || state.pendingCloseTabId != null) return;
    projectionOpen.current = true;
    useAppStore.setState({ importBusy: true });
    setProjection({ kind, tab: state.activeTabId, mesh: state.meshData, axes: projectionViewAxes() });
  };
  const closeProjection = () => {
    projectionOpen.current = false;
    setProjection(null);
    useAppStore.setState({ importBusy: false });
  };
  const [prefsOpen, setPrefsOpen] = useState(false);
  const t = useT();

  // Silent startup update check (dev builds and opted-out users never fire).
  useAutoUpdateCheck();

  // Sync the chosen theme to <html data-theme> so the static CSS variables in
  // theme.css resolve. No FOUC: theme.css is imported in main.tsx at load.
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  // Issue #7: with a close-requested listener attached, Tauri never
  // auto-closes the window - we must destroy() it ourselves. Re-subscribed on
  // language change so the dialog text always matches the active locale.
  useEffect(() => {
    let disposed = false;
    let unlisten: (() => void) | null = null;
    getCurrentWindow()
      .onCloseRequested(async (event) => {
        if (projectionApplying.current || textureImport.isApplying()) {
          event.preventDefault();
          return;
        }
        if (projectionOpen.current) closeProjection();
        if (textureImport.isOpen()) textureImport.cancel();
        const { meshData, paintDirty, tabs } = useAppStore.getState();
        // Nothing at stake -> fall through to the default close path.
        if (!meshData || !(paintDirty || tabs.some(tab => tab.dirty))) return;
        event.preventDefault();
        setConfirmExit(true);
      })
      .then((fn) => {
        if (disposed) fn();
        else unlisten = fn;
      });
    return () => {
      disposed = true;
      unlisten?.();
    };
    // t is re-created each render; language is the only real dependency.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [language]);

  return (
    <div style={styles.root}>
      {/* Top menu bar (File / View / Help) — conventional desktop entry
          points alongside the left tool Toolbar. */}
      <MenuBar onOpenPreferences={() => setPrefsOpen(true)} onImport={importStl} />

      <TabBar />

      {/* Main layout */}
      <div style={styles.main}>
        {/* Left toolbar */}
        <div style={styles.leftPanel}>
          <Toolbar onImport={importStl} onProjection={() => openModelDialog("projection")}
            onReference={() => openModelDialog("reference")} onBand={() => openModelDialog("band")} />
        </div>

        {/* Center viewport */}
        <div style={styles.viewport}>
          <Viewport />
        </div>

        {/* Issue #22: Photoshop-style history panel, docked as an extra
            column; toggled from 视图 → 历史记录. */}
        {historyPanelOpen && <HistoryPanel />}

        {/* Right panel */}
        <div style={styles.rightPanel}>
          <SegmentsPanel key={`segments-${activeTabId ?? "none"}`} />
          {hasMesh && <BrushSettings />}
          <ColorPanel key={`colors-${activeTabId ?? "none"}`} />
        </div>
      </div>

      {/* Bottom status bar */}
      <StatusBar onOpenPreferences={() => setPrefsOpen(true)} />

      {/* In-app debug log viewer (iteration 59): release builds can't open
          devtools, so logs surface here instead. */}
      <DebugLogViewer />

      {/* Issue #7: in-app exit confirmation (dark-themed, replaces the
          white native MessageBox). */}
      {confirmExit && <ExitConfirmDialog onCancel={() => setConfirmExit(false)} />}

      {/* Developer mode: experimental-feature toggles (per-feature checkboxes,
          persisted via cym-prefs). */}
      {prefsOpen && <PreferencesDialog onClose={() => setPrefsOpen(false)} />}

      {/* P0 2026-10-12: import failures (broken or unsupported STL / 3MF)
          surface as a modal instead of only a status-bar line. */}
      <ImportErrorDialog />

      {/* Issue #21: whole-window drop highlight while files hover, and the
          replace confirmation for a drop onto a loaded model. */}
      {dragOver && <DropOverlay />}
      {pendingReplacePath && (
        <DropReplaceDialog onCancel={cancelReplace} onConfirm={confirmReplace} />
      )}
      {projection?.kind === "projection" && <ProjectionDialog {...projection} onClose={closeProjection} applying={projectionApplying} />}
      {projection?.kind === "reference" && <ReferenceDialog {...projection} onClose={closeProjection} applying={projectionApplying} />}
      {projection?.kind === "band" && <BandDialog {...projection} onClose={closeProjection} applying={projectionApplying} />}
      {textureImport.session && (
        <TexturePreviewDialog
          session={textureImport.session}
          onApply={textureImport.apply}
          onCancel={textureImport.cancel}
          onColorLimit={textureImport.setColorLimit}
          onFitU1={textureImport.setFitU1}
          onRetry={textureImport.retry}
          onImportGeometry={(path) => {
            textureImport.cancel();
            void importGeometry(path);
          }}
        />
      )}

      {/* Update module: renders nothing while phase === "idle"; owns its own
          phases (available / downloading / ready / installing / error). */}
      <UpdateDialog />
    </div>
  );
}

const styles: Record<string, React.CSSProperties> = {
  root: {
    display: "flex",
    flexDirection: "column",
    height: "100vh",
    width: "100vw",
    overflow: "hidden",
    background: "var(--bg-root, #1e1e1e)",
    color: "var(--text-1, #eeeeee)",
    fontFamily:
      '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
  },
  main: {
    display: "flex",
    flex: 1,
    overflow: "hidden",
  },
  leftPanel: {
    display: "flex",
    padding: 8,
    overflowY: "auto",
  },
  viewport: {
    flex: 1,
    position: "relative",
    overflow: "hidden",
  },
  rightPanel: {
    width: 300,
    flexShrink: 0,
    padding: 8,
    display: "flex",
    flexDirection: "column",
    gap: 8,
    overflowY: "auto",
  },
};

export default App;
