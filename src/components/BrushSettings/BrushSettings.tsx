import { useEffect, useRef, useState } from "react";
import { useT } from "../../i18n";
import { useAppStore } from "../../store/appStore";
import { PaintTool } from "../../types/mesh";
import { isGradientTool } from "../../utils/gradientPaint";
import { WorkspaceIcon } from "../WorkspaceIcon";
import { OptionsPopover } from "../ColorPanel/OptionsPopover";
import { GradientSettings } from "./GradientSettings";
import { BrushRadius } from "./BrushRadius";
import "./brushSettings.css";

export function BrushSettings() {
  const t = useT();
  const zh = useAppStore(s => s.language === "zh");
  const activeTool = useAppStore(s => s.activeTool);
  const texturePlate = useAppStore(s => Boolean(s.meshData?.texturePainting));
  const gradientActive = useAppStore(s => s.gradientEnabled) && isGradientTool(activeTool) && !texturePlate;
  const missingGesture = useAppStore(s => s.hasGradientPaint && !s.gradientContext);
  const strength = useAppStore(s => s.brushStrength);
  const falloff = useAppStore(s => s.brushFalloff);
  const { setBrushStrength, setBrushFalloff } = useAppStore.getState();
  const [parametersOpen, setParametersOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const parameterName = zh ? "参数" : "Parameters";
  const hasFalloff = activeTool === PaintTool.Brush || activeTool === PaintTool.SmartBrush;
  const hasStrength = hasFalloff || activeTool === PaintTool.Spray;
  const fillCoversRegions = useAppStore(s => {
    const mesh = s.meshData;
    return activeTool === PaintTool.Fill && !!mesh?.faceCount &&
      mesh.segments.reduce((sum, region) => sum + region.faceCount, 0) === mesh.faceCount;
  });
  const hasRadius = hasStrength || activeTool === PaintTool.Eraser || (activeTool === PaintTool.Fill && !fillCoversRegions);
  const radiusName = t(activeTool === PaintTool.Fill ? "gradient.localFillRadius" : "brush.radius");

  useEffect(() => { setParametersOpen(false); }, [activeTool, gradientActive]);

  return (
    <section className="brush-options" aria-label={zh ? "工具属性" : "Tool options"}>
      <strong className="brush-options__name"><WorkspaceIcon name={activeTool} size={16} />{t(`toolName.${activeTool}`)}</strong>
      {fillCoversRegions && !gradientActive && <span>{zh ? "点击模型分区上色" : "Click a region to fill it"}</span>}
      {hasRadius && <BrushRadius label={radiusName} />}
      {hasStrength && !gradientActive && <>
        <button type="button" ref={trigger} aria-haspopup="dialog" aria-expanded={parametersOpen}
          className="brush-options__button" onClick={() => setParametersOpen(!parametersOpen)}>{parameterName} <span aria-hidden="true">▾</span></button>
        {parametersOpen && <OptionsPopover title={parameterName} trigger={trigger} onClose={() => setParametersOpen(false)}>
          <label className="brush-options__parameter">
            <span>{t("brush.strength")}</span>
            <input type="range" aria-label={t("brush.strength")} min={0.1} max={1} step={0.05}
              value={strength} onChange={e => setBrushStrength(e.target.valueAsNumber)} />
            <span className="brush-options__value">{Math.round(strength * 100)}%</span>
          </label>
          {hasFalloff && <label className="brush-options__parameter">
            <span>{t("brush.falloff")}</span>
            <select value={falloff} onChange={e => setBrushFalloff(e.target.value as typeof falloff)}>
              {(["smooth", "linear", "step"] as const).map(mode => <option key={mode} value={mode}>{t(`brush.${mode}`)}</option>)}
            </select>
          </label>}
        </OptionsPopover>}
      </>}
      {isGradientTool(activeTool) && <GradientSettings unavailable={texturePlate} />}
      {missingGesture && <small role="status" className="brush-options__notice">{t("gradient.contextUnavailable")}</small>}
    </section>
  );
}
