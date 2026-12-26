import { useEffect, useRef, useState } from "react";
import { useAppStore } from "../../store/appStore";
import { WorkspaceIcon } from "../WorkspaceIcon";
import { useRegionCopy } from "../SegmentsPanel/regionCopy";
import "./viewportDisplay.css";

const labels = {
  zh: { mode: "显示模式", studio: "工作室", raw: "原色", minimal: "极简",
    quality: "渲染质量", economy: "节能", standard: "标准", high: "高清" },
  en: { mode: "Display mode", studio: "Studio", raw: "Raw", minimal: "Minimal",
    quality: "Render quality", economy: "Eco", standard: "Standard", high: "High" },
};

export function ViewportDisplay() {
  const copy = useRegionCopy();
  const segmentView = useAppStore(s => s.segmentView);
  const hasRegions = useAppStore(s => s.segments.length > 0);
  const diagnostics = useAppStore(s => s.showViewportDiagnostics);
  const shading = useAppStore(s => s.shadingMode);
  const minimal = useAppStore(s => s.studioMinimal);
  const quality = useAppStore(s => s.renderQuality);
  const text = labels[useAppStore(s => s.language)];
  const preset = shading === "flat" ? "raw" : minimal ? "minimal" : "studio";
  const [open, setOpen] = useState(false);
  const group = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const closeOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !group.current?.contains(event.target)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); setOpen(false); trigger.current?.focus(); }
    };
    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("keydown", escape, true);
    return () => {
      document.removeEventListener("pointerdown", closeOutside);
      document.removeEventListener("keydown", escape, true);
    };
  }, [open]);
  return (
    <div className="viewport-display" ref={group}>
      <button aria-pressed={!segmentView} onClick={() => useAppStore.getState().setSegmentView(false)}>{copy.surface}</button>
      <button aria-pressed={segmentView} disabled={!hasRegions} onClick={() => useAppStore.getState().setSegmentView(true)}>{copy.region}</button>
      <button aria-label={copy.display} title={copy.display} aria-expanded={open} ref={trigger} onClick={() => setOpen(!open)}><WorkspaceIcon name="display" /></button>
      <button aria-label={copy.reset} title={copy.reset} onClick={() => useAppStore.getState().bumpViewReset()}><WorkspaceIcon name="fit" /></button>
      {open && <div className="viewport-display-popup" role="group" aria-label={copy.display}>
        <strong>{text.mode}</strong>
        <div role="group" aria-label={text.mode}>
          {(["studio", "raw", "minimal"] as const).map(mode => <button key={mode} aria-pressed={preset === mode} onClick={() => {
            const state = useAppStore.getState();
            state.setShadingMode(mode === "raw" ? "flat" : "shaded");
            state.setStudioMinimal(mode === "minimal");
          }}><span className={`sample-${mode}`} />{text[mode]}</button>)}
        </div>
        <strong>{text.quality}</strong>
        <div role="group" aria-label={text.quality}>
          {(["economy", "standard", "high"] as const).map(level => <button key={level} aria-pressed={quality === level}
            onClick={() => useAppStore.getState().setRenderQuality(level)}>{text[level]}</button>)}
        </div>
        <button aria-pressed={diagnostics} onClick={() => useAppStore.setState({ showViewportDiagnostics: !diagnostics })}>{copy.diagnostics}</button>
      </div>}
    </div>
  );
}
