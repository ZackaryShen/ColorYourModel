import { useId, useLayoutEffect, useRef, useState } from "react";
import { useAppStore } from "../../store/appStore";
import { formatBrushRadius } from "../../utils/brushRadius";

function parseRadius(raw: string) {
  const value = raw.trim().replace(",", ".");
  if (!/^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/.test(value)) return null;
  const mm = Number(value);
  return mm >= 0.5 && mm <= 200 ? mm : null;
}

function ExactRadius({ label, radius }: { label: string; radius: number }) {
  const input = useRef<HTMLInputElement>(null);
  const cancelled = useRef(false);
  const [draft, setDraft] = useState<string | null>(null);
  const [invalid, setInvalid] = useState(false);
  const zh = useAppStore(s => s.language === "zh");
  const tips = useAppStore(s => s.tooltipsEnabled);
  const error = useId();
  const editing = draft !== null;

  // Wheel and history changes supersede the edit, without replacing the field.
  useLayoutEffect(() => {
    setDraft(null);
    setInvalid(false);
  }, [radius]);

  // A model hit uses the radius on pointerdown, before the browser normally blurs a field.
  useLayoutEffect(() => {
    if (!editing) return;
    const field = input.current!;
    const outside = (e: PointerEvent) => {
      if (e.target === field) return;
      if (e.button === 0 && e.target instanceof HTMLCanvasElement && e.target.closest(".model-canvas")
          && parseRadius(field.value) === null) {
        e.preventDefault();
        e.stopPropagation();
        setInvalid(true);
        return;
      }
      field.blur();
    };
    document.addEventListener("pointerdown", outside, true);
    return () => document.removeEventListener("pointerdown", outside, true);
  }, [editing]);

  return <label className="brush-mm" title={tips ? (zh ? "输入半径，或用 ↑ ↓ 微调 0.1 mm" : "Type a radius or use ↑ ↓ for 0.1 mm steps") : undefined}>
    <input ref={input} type="text" inputMode="decimal" spellCheck={false} autoComplete="off"
      aria-label={label + " (mm)"} aria-invalid={invalid || undefined} aria-describedby={invalid ? error : undefined}
      value={draft ?? formatBrushRadius(radius)}
      onFocus={e => { cancelled.current = false; e.currentTarget.select(); }}
      onChange={e => { setDraft(e.target.value); setInvalid(false); }}
      onBlur={() => {
        const mm = draft === null ? null : parseRadius(draft);
        setInvalid(false);
        setDraft(null);
        const state = useAppStore.getState();
        if (!cancelled.current && mm !== null && mm !== radius && state.brushRadius === radius)
          state.setBrushRadius(mm);
      }}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing || e.keyCode === 229) return;
        if (e.key === "Enter" || e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          cancelled.current = e.key === "Escape";
          if (!cancelled.current && parseRadius(e.currentTarget.value) === null) setInvalid(true);
          else e.currentTarget.blur();
        } else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
          e.preventDefault();
          const next = (parseRadius(e.currentTarget.value) ?? radius) + (e.key === "ArrowUp" ? 0.1 : -0.1);
          setDraft(formatBrushRadius(Math.max(0.5, Math.min(200, next))));
          setInvalid(false);
        }
      }} />
    <span aria-hidden="true">mm</span>
    {invalid && <span role="alert" id={error} className="brush-mm__error">
      {zh ? "请输入 0.5–200 mm，最多两位小数。按 Esc 恢复。" : "Enter 0.5–200 mm, up to two decimal places. Esc restores the previous value."}
    </span>}
  </label>;
}

export function BrushRadius({ label }: { label: string }) {
  const radius = useAppStore(s => s.brushRadius);
  const epoch = useAppStore(s => s.tabEpoch);
  const tool = useAppStore(s => s.activeTool);
  const setRadius = useAppStore(s => s.setBrushRadius);
  const id = useId();
  return <div className="brush-options__radius">
    <label htmlFor={id}>{label}</label>
    <input id={id} type="range" min={0.5} max={200} step={0.01} value={radius}
      aria-valuetext={formatBrushRadius(radius) + " mm"}
      onChange={e => {
        const mm = e.currentTarget.valueAsNumber;
        setRadius(e.currentTarget.matches(":active") ? Math.round(mm * 2) / 2 : mm);
      }}
      onKeyDown={e => {
        if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) return;
        e.preventDefault();
        const up = e.key === "ArrowUp" || e.key === "ArrowRight";
        setRadius(Number((radius + (up ? 0.5 : -0.5)).toFixed(2)));
      }} />
    <ExactRadius key={epoch + "/" + tool} radius={radius} label={label} />
  </div>;
}
