import { useEffect, useId, useRef, useState } from "react";
import { useT } from "../../i18n";
import { useAppStore } from "../../store/appStore";
import { PaintTool } from "../../types/mesh";
import { gradientRamp, toHex } from "../../utils/colorFormat";
import { MAX_GRADIENT_STOPS, MIN_GRADIENT_STOPS, type GradientColor } from "../../utils/gradientPaint";
import { WorkspaceIcon } from "../WorkspaceIcon";
import { OptionsPopover } from "../ColorPanel/OptionsPopover";
import "./gradientSettings.css";

export function GradientSettings({ unavailable }: { unavailable: boolean }) {
  const t = useT();
  const stops = useAppStore(s => s.gradientStops);
  const zh = useAppStore(s => s.language === "zh");
  const enabled = useAppStore(s => s.gradientEnabled) && !unavailable;
  const setEnabled = useAppStore(s => s.setGradientEnabled);
  const hintId = useId();

  const [editing, setEditing] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (!enabled) setEditing(false); }, [enabled]);

  return (
    <div className="gradient-settings">
      <label className="gradient-settings__toggle">
        <input
          type="checkbox"
          checked={enabled}
          disabled={unavailable}
          aria-describedby={unavailable ? hintId : undefined}
          onChange={e => { setEnabled(e.currentTarget.checked); setEditing(e.currentTarget.checked); }}
        />
        <span>{t("gradient.mode")}</span>
      </label>
      {unavailable && <small id={hintId}>{t("gradient.textureUnavailable")}</small>}
      {enabled && <button ref={trigger} type="button" className="brush-options__button gradient-settings__edit"
        aria-haspopup="dialog" aria-expanded={editing} aria-label={t("gradient.stops")}
        onClick={() => setEditing(!editing)}>
        <span aria-hidden="true" style={{ background: gradientRamp(stops) }} />
        {stops.length}{zh ? " 色" : " stops"}
      </button>}
      {enabled && editing && <OptionsPopover title={t("gradient.stops")} onClose={() => setEditing(false)} trigger={trigger}>
        <GradientEditor />
      </OptionsPopover>}
    </div>
  );
}

export function appendCurrentStop() {
  const {gradientStops, currentColor, setGradientStops} = useAppStore.getState();
  if (gradientStops.length >= MAX_GRADIENT_STOPS) return;
  const [r,g,b] = currentColor;
  setGradientStops([...gradientStops,[r,g,b,255]]);
}

export function GradientEditor() {
  const t = useT();
  const zh = useAppStore(s => s.language === "zh");
  const stops = useAppStore(s => s.gradientStops);
  const setStops = useAppStore(s => s.setGradientStops);
  const current = useAppStore(s => s.currentColor);
  const context = useAppStore(s => s.gradientContext);
  const showSavedGuide = useAppStore(s => s.showSavedGradientGuide);
  const setSavedGuide = useAppStore(s => s.setSavedGradientGuide);

  function changeStop(index: number, hex: string) {
    const rgb = Number.parseInt(hex.slice(1), 16);
    const color: GradientColor = [(rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255, 255];
    setStops(stops.map((stop, i) => i === index ? color : stop));
  }

  function moveStop(index: number, delta: number) {
    const next = [...stops];
    const [stop] = next.splice(index, 1);
    next.splice(index + delta, 0, stop);
    setStops(next);
  }

  return (
    <fieldset className="gradient-settings__stops" aria-label={t("gradient.stops")}>
      <div className="gradient-settings__ramp">
        <div className="gradient-settings__preview"
          style={{ background: gradientRamp(stops) }}>
          {stops.map((color,index) => <i key={index} style={{background:toHex(color)}}/>)}
        </div>
        <button type="button" title={zh ? "反转渐变" : "Reverse gradient"} aria-label={zh ? "反转渐变" : "Reverse gradient"}
          onClick={() => setStops([...stops].reverse())}>
          <WorkspaceIcon name="reverse" size={17}/>
        </button>
      </div>
      <ol>
        {stops.map((color, index) => {
          const number = index + 1;
          const up = t("gradient.moveUp", number);
          const down = t("gradient.moveDown", number);
          const remove = t("gradient.remove", number);
          return (
            <li key={index}>
              <label>
                <input
                  type="color"
                  aria-label={t("gradient.stop", number)}
                  value={toHex(color)}
                  onChange={e => changeStop(index, e.currentTarget.value)}
                />
                <span>{toHex(color).toUpperCase()}</span>
                <small>{Math.round(index*100/(stops.length-1))}%</small>
              </label>
              <button type="button" className="cym-btn" title={up} aria-label={up} disabled={index === 0} onClick={() => moveStop(index, -1)}><WorkspaceIcon name="chevron" size={14} className="gradient-up"/></button>
              <button type="button" className="cym-btn" title={down} aria-label={down} disabled={number === stops.length} onClick={() => moveStop(index, 1)}><WorkspaceIcon name="chevron" size={14} className="gradient-down"/></button>
              <button type="button" className="cym-btn" title={remove} aria-label={remove} disabled={stops.length <= MIN_GRADIENT_STOPS} onClick={() => setStops(stops.filter((_, i) => i !== index))}><WorkspaceIcon name="close" size={14}/></button>
            </li>
          );
        })}
      </ol>
      <button
        type="button"
        className="cym-btn gradient-settings__add"
        disabled={stops.length >= MAX_GRADIENT_STOPS}
        onClick={appendCurrentStop}
      >
        <WorkspaceIcon name="plus" size={14}/>
        {t("gradient.add")}
        <i aria-hidden="true" style={{background:toHex(current)}}/>
      </button>
      {context && context.points.length > 1 && (
        <button
          type="button"
          className="cym-btn gradient-settings__saved-guide"
          aria-pressed={showSavedGuide}
          onClick={() => setSavedGuide(!showSavedGuide)}
        >
          {context.tool === PaintTool.Fill ? t("gradient.savedDirection") : t("gradient.savedPath")}
        </button>
      )}
    </fieldset>
  );
}
