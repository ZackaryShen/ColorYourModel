import { pendingEdits } from "./utils/pendingEdits";
import "./workspace.css";
import { TabBar } from "./components/TabBar";
import { useEffect, useRef, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { ProjectionDialog } from "./components/Projection/ProjectionDialog";
import type { MeshData } from "./types/mesh";
import { projectionViewAxes, Viewport } from "./components/Viewport/Viewport";
import { Toolbar } from "./components/Toolbar/Toolbar";
import { ColorPanel } from "./components/ColorPanel/ColorPanel";
import { SegmentsPanel } from "./components/SegmentsPanel/SegmentsPanel";
import { SeedPanel } from "./components/SeedPanel";
import { BrushSettings } from "./components/BrushSettings/BrushSettings";
import { StatusBar } from "./components/StatusBar/StatusBar";
import { WorkspaceGuide } from "./components/WorkspaceGuide/WorkspaceGuide";
import { useWorkspaceMotion } from "./hooks/useWorkspaceMotion";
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
import { RecentFiles } from "./components/Welcome/Welcome";
import { useTextureImport } from "./hooks/useTextureImport";
import { TexturePreviewDialog } from "./components/TexturePreview/TexturePreviewDialog";
import { useAppStore } from "./store/appStore";
import { useT } from "./i18n";

function App() {
  useWorkspaceMotion();
  const [guideReplay, setGuideReplay] = useState(0);
  const [projectionRequest, setProjectionRequest] = useState(0);
  const activeTabId = useAppStore(s => s.activeTabId);
  const seedSession = useAppStore(s => s.isLoaded && s.activeTool === "seed" ? s.tabEpoch : null);
  const viewport = useRef<HTMLDivElement>(null);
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
  const { importStl, importFromPath, importGeometry, importSample, pendingReplacePath, confirmReplace, cancelReplace } =
    useImportStl(textureImport.open);
  const { dragOver } = useDropImport(importFromPath);
  const [confirmExit, setConfirmExit] = useState(false);
  const [projection, setProjection] = useState<{
    tab: number;
    mesh: MeshData;
    axes: ReturnType<typeof projectionViewAxes>;
  } | null>(null);
  const projectionOpen = useRef(false);
  const projectionApplying = useRef(false);
  const openProjection = async () => {
    const pending = pendingEdits();
    if (pending) await pending;
    const state = useAppStore.getState();
    if (!state.activeTabId || !state.meshData || state.isLoading || state.importBusy ||
        state.saveBusy || state.pendingImportPath || state.pendingCloseTabId != null) return;
    projectionOpen.current = true;
    useAppStore.setState({ importBusy: true });
    setProjection({ tab: state.activeTabId, mesh: state.meshData, axes: projectionViewAxes() });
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
    document.documentElement.lang = language === "zh" ? "zh-CN" : "en";
  }, [theme, language]);

  // Issue #7: with a close-requested listener attached, Tauri never
  // auto-closes the window - we must destroy() it ourselves. Re-subscribed on
  // language change so the dialog text always matches the active locale.
  useEffect(() => {
    let disposed = false;
    let unlisten: (() => void) | null = null;
    getCurrentWindow()
      .onCloseRequested(async (event) => {
        const state = useAppStore.getState();
        if (state.saveBusy || (state.importBusy && !projectionOpen.current && !textureImport.isOpen()) ||
            projectionApplying.current || textureImport.isApplying()) {
          event.preventDefault();
          return;
        }
        if (projectionOpen.current) closeProjection();
        if (textureImport.isOpen()) textureImport.cancel();
        const pending = pendingEdits();
        if (pending) {
          event.preventDefault();
          await pending;
          if (disposed) return;
          const latest = useAppStore.getState();
          if (latest.importBusy || latest.saveBusy) return;
          if (latest.paintDirty || latest.tabs.some(tab => tab.dirty)) setConfirmExit(true);
          else await getCurrentWindow().close();
          return;
        }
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
    <div className="workspace">
      <MenuBar onOpenPreferences={() => setPrefsOpen(true)} onImport={importStl} documents={<TabBar />} />
      <main className="workspace-main">
        <div className="workspace-rail">
          <Toolbar onProjection={openProjection} projectionRequest={projectionRequest} />
        </div>
        <div className="workspace-studio">
          {hasMesh && <BrushSettings />}
          <div className="workspace-viewport" ref={viewport}>
            <Viewport onImport={importStl} onExample={importSample} />
          </div>
          <ColorPanel key={activeTabId ?? "empty"} />
        </div>
        <aside className="workspace-inspector">
          <div className="inspector-tabs" role="tablist" aria-label={t("workspace.inspector")}>
            {(["regions", "history"] as const).map((tab, index) => {
              const active = historyPanelOpen === (tab === "history");
              return (
                <button key={tab} id={`tab-${tab}`} role="tab"
                  aria-controls={`panel-${tab}`} aria-selected={active} tabIndex={active ? 0 : -1}
                  onClick={() => useAppStore.getState().setHistoryPanelOpen(tab === "history")}
                  onKeyDown={event => {
                    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
                    event.preventDefault();
                    const next = event.key === "Home" ? 0 : event.key === "End" ? 1 : 1 - index;
                    useAppStore.getState().setHistoryPanelOpen(next === 1);
                    document.getElementById(next === 1 ? "tab-history" : "tab-regions")?.focus();
                  }}>
                  {t(tab === "regions" ? "segments.title" : "history.title")}
                </button>
              );
            })}
          </div>
          <div className="inspector-body" id="panel-regions" role="tabpanel"
            aria-labelledby="tab-regions" hidden={historyPanelOpen}>
            <SegmentsPanel key={activeTabId ?? "empty"} />
            {!hasMesh && <RecentFiles open={importFromPath} />}
          </div>
          <div className="inspector-body" id="panel-history" role="tabpanel"
            aria-labelledby="tab-history" hidden={!historyPanelOpen}>
            {historyPanelOpen && <HistoryPanel />}
          </div>
          {seedSession !== null && <SeedPanel key={`seed-${seedSession}`} viewport={viewport} />}
          <WorkspaceGuide replayKey={guideReplay} onLocateProjection={() => setProjectionRequest(request => request + 1)}
            blocked={prefsOpen || confirmExit || dragOver || !!pendingReplacePath || !!projection || !!textureImport.session} />
        </aside>
      </main>
      <StatusBar onOpenPreferences={() => setPrefsOpen(true)} />

      {/* In-app debug log viewer (iteration 59): release builds can't open
          devtools, so logs surface here instead. */}
      <DebugLogViewer />

      {/* Issue #7: in-app exit confirmation (dark-themed, replaces the
          white native MessageBox). */}
      {confirmExit && <ExitConfirmDialog onCancel={() => setConfirmExit(false)} />}

      {/* Developer mode: experimental-feature toggles (per-feature checkboxes,
          persisted via cym-prefs). */}
      {prefsOpen && <PreferencesDialog onClose={() => setPrefsOpen(false)} onReplayGuide={() => {
        setPrefsOpen(false);
        setGuideReplay(n => n + 1);
      }} />}

      {/* P0 2026-10-12: import failures (broken or unsupported STL / 3MF)
          surface as a modal instead of only a status-bar line. */}
      <ImportErrorDialog />

      {/* Issue #21: whole-window drop highlight while files hover, and the
          replace confirmation for a drop onto a loaded model. */}
      {dragOver && <DropOverlay />}
      {pendingReplacePath && (
        <DropReplaceDialog onCancel={cancelReplace} onConfirm={confirmReplace} />
      )}
      {projection && <ProjectionDialog {...projection} onClose={closeProjection} applying={projectionApplying} />}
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

export default App;
