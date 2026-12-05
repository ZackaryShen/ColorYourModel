import { listen } from "@tauri-apps/api/event";
import { useEffect, useId, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useAppStore } from "../../store/appStore";
import { PaintTool } from "../../types/mesh";
import { useTauriCommand } from "../../hooks/useTauriCommand";
import { useUndoRedo } from "../../hooks/useHistory";
import { log } from "../../utils/logger";
import { useT } from "../../i18n";
import { useProjectSave } from "../../hooks/useProjectSave";
import { isGradientTool } from "../../utils/gradientPaint";
import { hintKeyForTool } from "../../utils/controlsHint";
import "./toolbar.css";

const TOOL_KEYS: { tool: PaintTool; icon: string; i18nKey: string }[] = [
  { tool: PaintTool.View, icon: "🖐️", i18nKey: "tool.view" },
  { tool: PaintTool.Fill, icon: "🪣", i18nKey: "tool.fill" },
  { tool: PaintTool.Brush, icon: "🖌️", i18nKey: "tool.brush" },
  { tool: PaintTool.Spray, icon: "💨", i18nKey: "tool.spray" },
  { tool: PaintTool.SmartBrush, icon: "🎯", i18nKey: "tool.smart" },
  { tool: PaintTool.Eyedropper, icon: "💧", i18nKey: "tool.eyedropper" },
  { tool: PaintTool.Eraser, icon: "🧹", i18nKey: "tool.eraser" },
  { tool: PaintTool.Segment, icon: "✂️", i18nKey: "tool.segment" },
  { tool: PaintTool.Lasso, icon: "📍", i18nKey: "tool.lasso" },
  { tool: PaintTool.Seed, icon: "🌱", i18nKey: "tool.seed" },
];

export function Toolbar({ onImport, onProjection, onReference, onBand }: {
  onImport: () => Promise<void>;
  onProjection?: () => void;
  onReference?: () => void;
  onBand?: () => void;
}) {
  const features = useAppStore(s => s.experimentalFeatures);
  const t = useT();
  const activeTool = useAppStore((s) => s.activeTool);
  const setActiveTool = useAppStore((s) => s.setActiveTool);
  const isLoaded = useAppStore((s) => s.isLoaded);
  const isLoading = useAppStore((s) => s.isLoading);
  const setStatusMessage = useAppStore((s) => s.setStatusMessage);
  const setImportProgress = useAppStore((s) => s.setImportProgress);
  // Segment-progress listener writes to a separate slice so the ProgressBar
  // can render the canonical "Stage X/Y" plan instead of the raw loader stage
  // string. `loadingKind` lets the shared overlay pick which slice to read.
  const setSegmentProgress = useAppStore((s) => s.setSegmentProgress);
  const setLoadingKind = useAppStore((s) => s.setLoadingKind);
  const gradientEnabled = useAppStore(s => s.gradientEnabled && !s.meshData?.texturePainting);
  const brushRadius = useAppStore((s) => s.brushRadius);
  const brushStrength = useAppStore((s) => s.brushStrength);
  const { undo, redo, historyState } = useTauriCommand();
  const { undo: doUndo, redo: doRedo, canUndo, canRedo } = useUndoRedo({ undo, redo, historyState });
  const historyPanelOpen = useAppStore((s) => s.historyPanelOpen);
  const setHistoryPanelOpen = useAppStore((s) => s.setHistoryPanelOpen);
  const { saveProject } = useProjectSave();
  const saveBusy = useAppStore((s) => s.saveBusy);
  const importBusy = useAppStore((s) => s.importBusy);
  const busyReason = isLoading || importBusy || saveBusy ? t("toolbar.operationInProgress") : undefined;
  const modelActionReason = busyReason ?? (!isLoaded ? t("toolbar.modelRequired") : undefined);
  // Register progress listeners at mount time (avoids race condition + leak)
  useEffect(() => {
    const unlistenImport = listen<{ progress: number; stage: string }>(
      "import-progress",
      (e) => {
        log.debug("Toolbar", "import-progress", e.payload);
        setImportProgress(e.payload.progress, e.payload.stage);
        setLoadingKind("import");
      }
    );
    const unlistenSegment = listen<{ progress: number; stage: string }>(
      "segment-progress",
      (e) => {
        log.debug("Toolbar", "segment-progress", e.payload);
        setSegmentProgress(e.payload.progress, e.payload.stage);
        setLoadingKind("segment");
      }
    );
    return () => {
      unlistenImport.then((fn) => fn());
      unlistenSegment.then((fn) => fn());
    };
  }, [setImportProgress, setSegmentProgress, setLoadingKind]);

  return (
    <div style={styles.container}>
      <div style={styles.section}>
        <ToolbarAction
          label={t("toolbar.import")}
          description={t("toolbar.importTip")}
          unavailable={busyReason}
          onClick={onImport}
        >
          <span aria-hidden="true">{isLoading ? "..." : "📂"}</span>
        </ToolbarAction>
        <ToolbarAction
          label={t("toolbar.projection")}
          description={t("toolbar.projectionTip")}
          unavailable={modelActionReason}
          onClick={onProjection}
        >
          <svg className="toolbar-projection-icon" viewBox="0 0 24 24" aria-hidden="true">
            <rect x="2" y="3" width="20" height="18" rx="3" fill="none" stroke="currentColor" strokeWidth="2" />
            <circle cx="16.5" cy="8.5" r="2" fill="currentColor" />
            <path d="m4 17 5-6 4.5 4.5 2.5-2.5 4 4v2H4z" fill="currentColor" />
          </svg>
        </ToolbarAction>
        {features.referenceRegions && <ToolbarAction label={t("exp.referenceRegions")} description={t("exp.referenceRegionsHint")} unavailable={modelActionReason} onClick={onReference}><span aria-hidden="true">◉</span></ToolbarAction>}
        {features.scadBand && <ToolbarAction label={t("exp.scadBand")} description={t("exp.scadBandHint")} unavailable={modelActionReason} onClick={onBand}><span aria-hidden="true">◒</span></ToolbarAction>}
        <ToolbarAction
          label={t("toolbar.saveProject")}
          description={t("toolbar.saveProjectTip")}
          unavailable={modelActionReason}
          onClick={() => void saveProject()}
        >
          <span aria-hidden="true">💾</span>
        </ToolbarAction>
      </div>

      <div style={styles.divider} />

      <div style={styles.section}>
        {TOOL_KEYS.map((item) => {
          // Build dynamic tooltip with current parameters for brush-type tools
          const gradient = gradientEnabled && isGradientTool(item.tool);
          let tip = gradient ? t(hintKeyForTool(item.tool, true)) : t(item.i18nKey);
          if (gradient && item.tool === PaintTool.Brush) {
            tip += ` [${t("brush.radius")}: ${brushRadius}mm]`;
          } else if (
            item.tool === PaintTool.Brush ||
            item.tool === PaintTool.Spray ||
            item.tool === PaintTool.SmartBrush
          ) {
            tip += ` [${t("brush.radius")}: ${brushRadius}mm, ${t("brush.strength")}: ${(brushStrength * 100).toFixed(0)}%]`;
          }
          return (
            <button
              key={item.tool}
              onClick={(e) => {
                e.currentTarget.blur(); // drop focus so the just-clicked button
                // doesn't keep a focus-ring + hover filter together with the
                // newly-active tool's border (looked like "two tools active").
                log.info("Toolbar", "tool click", { tool: item.tool, from: activeTool });
                setActiveTool(item.tool);
              }}
              className="cym-btn"
              style={{
                ...styles.toolButton,
                ...(activeTool === item.tool ? styles.toolActive : {}),
              }}
              title={tip}
            >
              {item.icon}
            </button>
          );
        })}
      </div>

      <div style={styles.divider} />

      <div style={styles.section}>
        <button
          onClick={doUndo}
          disabled={!canUndo}
          className="cym-btn"
          style={styles.button}
          title={t("toolbar.undo")}
        >
          ↶
        </button>
        <button
          onClick={doRedo}
          disabled={!canRedo}
          className="cym-btn"
          style={styles.button}
          title={t("toolbar.redo")}
        >
          ↷
        </button>
        {/* Issue #22: the history panel is the visual front-end of the same
            timeline these two buttons drive, so its toggle lives next door. */}
        <button
          onClick={() => setHistoryPanelOpen(!historyPanelOpen)}
          className="cym-btn"
          style={{
            ...styles.toolButton,
            ...(historyPanelOpen ? styles.toolActive : {}),
          }}
          title={t("toolbar.historyPanel")}
        >
          🕘
        </button>
      </div>
    </div>
  );
}

function ToolbarAction({
  label,
  description,
  unavailable,
  onClick,
  children,
}: {
  label: string;
  description: string;
  unavailable?: string;
  onClick?: () => void;
  children: ReactNode;
}) {
  const id = useId();
  const [anchor, setAnchor] = useState<{ left: number; top: number } | null>(null);
  const show = (element: HTMLElement) => {
    const rect = element.getBoundingClientRect();
    setAnchor({ left: rect.right, top: rect.top + rect.height / 2 });
  };
  const hide = () => setAnchor(null);
  const visible = anchor !== null;
  useEffect(() => {
    if (!visible) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") hide();
    };
    document.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", hide);
    window.addEventListener("scroll", hide, true);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", hide);
      window.removeEventListener("scroll", hide, true);
    };
  }, [visible]);

  return (
    <div
      className="toolbar-action"
      data-unavailable={unavailable ? "" : undefined}
      onPointerEnter={(event) => show(event.currentTarget)}
      onPointerLeave={hide}
    >
      <button
        className="cym-btn"
        style={styles.button}
        aria-label={label}
        aria-describedby={id}
        disabled={!!unavailable}
        onFocus={(event) => show(event.currentTarget)}
        onBlur={hide}
        onClick={() => {
          hide();
          onClick?.();
        }}
      >
        {children}
      </button>
      {createPortal(
        <div className="toolbar-tooltip-anchor" style={anchor ?? undefined} hidden={!visible}>
          <div className="toolbar-tooltip" role="tooltip" id={id}>
            <strong aria-hidden="true">{label}</strong>
            <div>{description}</div>
            {unavailable && <div className="toolbar-tooltip-reason">{unavailable}</div>}
          </div>
        </div>,
        document.body,
      )}
    </div>
  );
}

const styles: Record<string, React.CSSProperties> = {
  container: {
    display: "flex",
    flexDirection: "column",
    gap: 4,
    padding: 8,
    background: "var(--bg-panel, #2d2d2d)",
    borderRadius: 8,
    minWidth: 56,
    alignItems: "center",
  },
  section: {
    display: "flex",
    flexDirection: "column",
    gap: 4,
  },
  button: {
    // Same footprint as the tool buttons: import/export used to render
    // smaller (6px/8px padding vs the 40×40 tool squares), which read as a
    // second, mismatched toolbar row (GUI audit round 2, B13).
    width: 40,
    height: 40,
    border: "none",
    borderRadius: 8,
    background: "var(--bg-hover, #444444)",
    color: "var(--text-1, #eeeeee)",
    cursor: "pointer",
    fontSize: 18,
    whiteSpace: "nowrap" as const,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
  },
  toolButton: {
    width: 40,
    height: 40,
    border: "2px solid transparent",
    borderRadius: 8,
    background: "var(--bg-elevated, #3a3a3a)",
    color: "var(--text-1, #eeeeee)",
    cursor: "pointer",
    fontSize: 18,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
  },
  toolActive: {
    borderColor: "var(--accent, #4a9eff)",
    background: "var(--bg-active, #3a5a7a)",
    // Inset shadow + outer glow so the active state stays clearly distinct
    // from the hover state (a 1.15× brightness filter on a neighbour button
    // could otherwise read as "two tools active at once").
    boxShadow:
      "inset 0 0 0 2px var(--accent, #4a9eff), 0 0 0 2px var(--accent, #4a9eff)",
  },
  divider: {
    width: "80%",
    height: 1,
    background: "var(--border, #555555)",
    margin: "4px 0",
  },
};
