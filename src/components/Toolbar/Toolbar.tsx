import { listen } from "@tauri-apps/api/event";
import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useAppStore } from "../../store/appStore";
import { toolShortcutKeys } from "../../utils/shortcuts";
import { formatBrushRadius } from "../../utils/brushRadius";
import { listenViewportKeydown } from "../../utils/viewportKeyboard";
import { PaintTool } from "../../types/mesh";
import { useTauriCommand } from "../../hooks/useTauriCommand";
import { useT } from "../../i18n";
import { log } from "../../utils/logger";
import { isGradientTool } from "../../utils/gradientPaint";
import { hintKeyForTool } from "../../utils/controlsHint";
import { resetGateTransition, type ResetPhase } from "../../utils/resetGate";
import { ResetConfirmDialog } from "../ResetConfirmDialog";
import { WorkspaceIcon } from "../WorkspaceIcon";
import { navigationLabel } from "./navigationLabels";
import "./toolbar.css";

const groups = {
  regions: [PaintTool.Seed, PaintTool.Segment, PaintTool.Lasso],
  paint: [PaintTool.Fill, PaintTool.Brush, PaintTool.SmartBrush, PaintTool.Spray, PaintTool.Eyedropper, PaintTool.Eraser],
  surface: [],
} satisfies Record<string, PaintTool[]>;

type Group = keyof typeof groups;
const groupOrder: Group[] = ["regions", "paint", "surface"];

export function Toolbar({ onProjection, projectionRequest = 0 }: { onProjection: () => void; projectionRequest?: number }) {
  const t = useT();
  const language = useAppStore((s) => s.language);
  const activeTool = useAppStore((s) => s.activeTool);
  const setActiveTool = useAppStore((s) => s.setActiveTool);
  const isLoaded = useAppStore((s) => s.isLoaded);
  const busy = useAppStore(s => s.isLoading || s.importBusy || s.saveBusy || !!s.pendingImportPath || s.pendingCloseTabId != null);
  const tabEpoch = useAppStore(s => s.tabEpoch);
  const setImportProgress = useAppStore((s) => s.setImportProgress);
  const setSegmentProgress = useAppStore((s) => s.setSegmentProgress);
  const setLoadingKind = useAppStore((s) => s.setLoadingKind);
  const gradientEnabled = useAppStore(s => s.gradientEnabled && !s.meshData?.texturePainting);
  const brushRadius = useAppStore((s) => s.brushRadius);
  const brushStrength = useAppStore((s) => s.brushStrength);
  const unavailable = busy ? t("toolbar.operationInProgress") : !isLoaded ? t("toolbar.modelRequired") : undefined;
  const [expanded, setExpanded] = useState<Record<Group, boolean>>(() => ({
    regions: groups.regions.some(tool => tool === activeTool),
    paint: true,
    surface: false,
  }));
  const railId = useId();
  const nav = useRef<HTMLElement>(null);
  const lastY = useRef<number | null>(null);
  const compact = useAppStore(s => s.compactTools);
  const pinned = useAppStore(s => s.pinnedTools);
  const setCompact = useAppStore(s => s.setCompactTools);
  const setPinned = useAppStore(s => s.setPinnedTools);
  const options = useRef<HTMLDialogElement>(null);
  const zh = language === "zh";
  const customize = zh ? "自定义工具栏" : "Customize tools";
  useLayoutEffect(() => {
    const rail = nav.current;
    const item = rail?.querySelector<HTMLElement>('.workspace-tool[aria-pressed="true"]');
    if (!item || !rail) { lastY.current = null; return; }
    const top = item.getBoundingClientRect().top - rail.getBoundingClientRect().top + rail.scrollTop;
    const from = lastY.current;
    lastY.current = top;
    if (from === null || from === top || document.documentElement.dataset.motion !== "full") return;
    const bar = rail.querySelector<HTMLElement>(".tool-travel");
    if (!bar?.animate) return;
    bar.style.top = top + "px";
    bar.style.left = item.offsetLeft + "px";
    bar.style.height = item.offsetHeight + "px";
    const transition = bar.animate([
      { transform: "translateY("+ (from-top) +"px)", opacity:.65 },
      { transform: "translateY(0)", opacity:1, offset:.82 },
      { transform: "translateY(0)", opacity:0 },
    ],{duration:235,easing:"cubic-bezier(.22,.76,.28,1)"});
    return () => transition.cancel();
  }, [activeTool,compact,pinned,expanded]);
  const surface = useRef<HTMLDivElement>(null);
  const [locating, setLocating] = useState(false);

  useLayoutEffect(() => {
    if (!projectionRequest) return;
    setExpanded(previous => ({ ...previous, surface: true }));
    setLocating(true);
    const timeout = window.setTimeout(() => setLocating(false), 1800);
    return () => window.clearTimeout(timeout);
  }, [projectionRequest]);
  useLayoutEffect(() => {
    if (locating && expanded.surface) {
      surface.current?.scrollIntoView?.({ block: "nearest" });
    }
  }, [locating, expanded.surface]);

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

  useEffect(() => listenViewportKeydown(event => {
    if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    const tool = (Object.keys(toolShortcutKeys) as PaintTool[]).find(id => toolShortcutKeys[id] === event.key.toUpperCase());
    if (!tool) return;
    event.preventDefault();
    setActiveTool(tool);
    const group = groupOrder.find(id => (groups[id] as PaintTool[]).includes(tool));
    if (group) setExpanded(previous => previous[group] ? previous : { ...previous, [group]: true });
  }), [setActiveTool]);

  const toolButton = (tool: PaintTool) => {
    const gradient = gradientEnabled && isGradientTool(tool);
    const hintKey = tool === PaintTool.Eyedropper ? "tool.eyedropper" : `tool.${tool}`;
    let description = gradient ? t(hintKeyForTool(tool, true)) : t(hintKey);
    if (tool === PaintTool.Brush || tool === PaintTool.Spray || tool === PaintTool.SmartBrush) {
      description += ` · ${t("brush.radius")} ${formatBrushRadius(brushRadius)} mm`;
      if (!gradient) description += ` · ${t("brush.strength")} ${Math.round(brushStrength * 100)}%`;
    }
    return (
      <ToolbarAction key={tool} label={t(`toolName.${tool}`)} pressed={activeTool === tool}
        shortcut={toolShortcutKeys[tool]} description={description} onClick={() => setActiveTool(tool)}>
        <WorkspaceIcon name={tool} />
      </ToolbarAction>
    );
  };

  return (
    <nav className="workspace-tools" ref={nav} data-compact={compact} aria-label={navigationLabel("rail", language)}>
      <i className="tool-travel" aria-hidden/>
      <div className="workspace-view-tool">{toolButton(PaintTool.View)}</div>
      {pinned.length > 0 && <section className="tool-favorites" aria-label={zh ? "常用工具" : "Favorites"}>
        {!compact && <h3><WorkspaceIcon name="pin" size={12}/>{zh ? "常用工具" : "Favorites"}</h3>}
        {pinned.map(toolButton)}
      </section>}
      {groupOrder.map(group => {
        const id = `${railId}-${group}`;
        const remaining = groups[group].filter(tool => !pinned.includes(tool));
        if (group === "paint" && !remaining.length) return null;
        return (
          <section key={group} className="workspace-tool-group">
            <button type="button" className="workspace-tool-group-title" aria-controls={id}
              aria-expanded={expanded[group]} aria-label={navigationLabel(group, language)}
              title={compact ? navigationLabel(group,language) : undefined}
              onClick={() => setExpanded(previous => ({ ...previous, [group]: !previous[group] }))}>
              {compact ? <WorkspaceIcon name={group === "regions" ? "regions" : group === "paint" ? "swatches" : "projection"} size={15}/> : navigationLabel(group, language)}
              <WorkspaceIcon name="chevron" size={12} />
            </button>
            <div hidden={!expanded[group]} id={id} ref={group === "surface" ? surface : undefined}
              data-locate={group === "surface" && locating ? "projection" : undefined}>
              {expanded[group] && remaining.map(toolButton)}
              {group === "regions" && <ResetRegions key={tabEpoch} unavailable={unavailable} />}
              {group === "surface" && <ToolbarAction label={t("toolbar.projection")} description={t("toolbar.projectionTip")}
                unavailable={unavailable} onClick={onProjection}>
                <WorkspaceIcon name="projection" />
              </ToolbarAction>}
            </div>
          </section>
        );
      })}
      <button className="rail-configure" aria-label={customize} title={customize} onClick={() => options.current?.showModal()}>
        <WorkspaceIcon name="rail" size={16}/>{!compact && customize}
      </button>
      <dialog className="tool-options" aria-label={customize} ref={options} onClick={e => {
        if (e.target === e.currentTarget) options.current?.close();
      }}>
        <div>
          <header><strong>{customize}</strong><button aria-label={zh ? "关闭" : "Close"} onClick={() => options.current?.close()}><WorkspaceIcon name="close" size={16}/></button></header>
          <label><input type="checkbox" checked={compact} onChange={e => setCompact(e.target.checked)}/>{zh ? "仅显示图标" : "Icons only"}</label>
          <h3>{zh ? "置顶常用工具" : "Pin favorites to the top"}</h3>
          {[...pinned, ...[...groups.regions,...groups.paint].filter(tool => !pinned.includes(tool))].map((tool,i) => {
            const label = t(`toolName.${tool}`);
            const move = (delta:number) => {
              const next = [...pinned];
              next.splice(i,1);
              next.splice(i+delta,0,tool);
              setPinned(next);
            };
            return <div className="pin-option" key={tool}>
              <label><input type="checkbox" checked={pinned.includes(tool)} onChange={e => setPinned(e.target.checked ? [...pinned,tool] : pinned.filter(id => id !== tool))}/>
                <WorkspaceIcon name={tool} size={17}/>{label}</label>
              {pinned.includes(tool) && <>
                <button aria-label={(zh ? "上移 " : "Move up ")+label} disabled={!i} onClick={() => move(-1)}><WorkspaceIcon name="chevron" size={13}/></button>
                <button aria-label={(zh ? "下移 " : "Move down ")+label} disabled={i===pinned.length-1} onClick={() => move(1)}><WorkspaceIcon name="chevron" size={13}/></button>
              </>}
            </div>;
          })}
          <footer>
            <button onClick={() => {setCompact(false);setPinned([]);}}>{zh ? "恢复默认" : "Reset"}</button>
            <button onClick={() => options.current?.close()}>{zh ? "完成" : "Done"}</button>
          </footer>
        </div>
      </dialog>
    </nav>
  );
}

function ResetRegions({ unavailable }: { unavailable?: string }) {
  const t = useT();
  const language = useAppStore(s => s.language);
  const { resetSegmentation } = useTauriCommand();
  const [phase, setPhase] = useState<ResetPhase>("idle");
  const confirm = async () => {
    if (phase !== "confirming" || unavailable) return;
    setPhase(current => resetGateTransition(current, "confirm"));
    try {
      await resetSegmentation();
    } catch {
      // The command publishes the localised failure in the status bar.
    } finally {
      setPhase(current => resetGateTransition(current, "settled"));
    }
  };
  return <>
    <ToolbarAction label={navigationLabel("reset", language)} description={t("segments.resetHint")}
      unavailable={unavailable} onClick={() => setPhase(current => resetGateTransition(current, "request"))}>
      <WorkspaceIcon name="reset" />
    </ToolbarAction>
    {phase !== "idle" && <ResetConfirmDialog running={phase === "running"}
      onConfirm={confirm} onCancel={() => setPhase(current => resetGateTransition(current, "cancel"))} />}
  </>;
}

function ToolbarAction({
  label,
  description,
  unavailable,
  onClick,
  children,
  pressed,
  shortcut,
}: {
  label: string;
  description: string;
  unavailable?: string;
  onClick?: () => void;
  children: ReactNode;
  pressed?: boolean;
  shortcut?: string;
}) {
  const id = useId();
  const wrapper = useRef<HTMLDivElement>(null);
  const showTips = useAppStore(s => s.tooltipsEnabled);
  const [anchor, setAnchor] = useState<{ left: number; top: number } | null>(null);
  const show = (element: HTMLElement) => {
    if (!showTips) return;
    const rect = element.getBoundingClientRect();
    setAnchor({ left: rect.right, top: rect.top + rect.height / 2 });
  };
  const hide = () => setAnchor(null);
  const visible = showTips && anchor !== null;
  useEffect(() => {
    if (!visible) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") hide();
    };
    document.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", hide);
    const onScroll = () => {
      const element = wrapper.current;
      if (!element?.contains(document.activeElement)) return hide();
      const clip = element.closest("nav")?.getBoundingClientRect();
      const rect = element.getBoundingClientRect();
      if (clip && (rect.bottom < clip.top || rect.top > clip.bottom)) return hide();
      // Keyboard focus auto-scrolls the rail at short window heights.
      show(element);
    };
    window.addEventListener("scroll", onScroll, true);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", hide);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [visible]);

  return (
    <div
      ref={wrapper}
      className="toolbar-action"
      data-unavailable={unavailable ? "" : undefined}
      onPointerEnter={(event) => show(event.currentTarget)}
      onPointerLeave={event => { if (!event.currentTarget.contains(document.activeElement)) hide(); }}
      tabIndex={unavailable ? 0 : undefined}
      role={unavailable ? "group" : undefined}
      aria-label={unavailable ? label : undefined}
      aria-describedby={unavailable ? id : undefined}
      onFocus={(event) => show(event.currentTarget)}
      onBlur={hide}
    >
      <button
        type="button"
        className="workspace-tool"
        aria-pressed={pressed}
        aria-keyshortcuts={shortcut}
        aria-label={label}
        aria-describedby={id}
        disabled={!!unavailable}
        onClick={() => {
          hide();
          onClick?.();
        }}
      >
        {children}
        <span>{label}</span>
        {shortcut && <kbd aria-hidden="true">{shortcut}</kbd>}
      </button>
      {!visible && <span hidden id={id}>{description}{unavailable && " · " + unavailable}</span>}
      {visible && createPortal(
        <div className="toolbar-tooltip-anchor" style={anchor}>
          <div className="toolbar-tooltip" role="tooltip" id={id}>
            <strong aria-hidden="true">{children}<span>{label}</span>{shortcut && <kbd>{shortcut}</kbd>}</strong>
            <div>{description}</div>
            {unavailable && <div className="toolbar-tooltip-reason">{unavailable}</div>}
          </div>
        </div>,
        document.body,
      )}
    </div>
  );
}
