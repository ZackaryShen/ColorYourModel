import { useState, type PointerEvent } from "react";
import { toHex } from "../../utils/colorFormat";
import { WorkspaceIcon } from "../WorkspaceIcon";
import type { Rgb } from "../../types/export";
import { parseColour, toHSV, toRGB, type Hsv } from "./colourMath";
import "./colourPicker.css";

interface Props {
  initial: string;
  recent: string[];
  zh: boolean;
  onApply: (rgb: Rgb) => void;
}

export function ColourPicker({ initial, recent, zh, onApply }: Props) {
  // Retain fractional HSV and achromatic hue so edits never quantize another channel.
  const [hsv, setHsv] = useState(() => toHSV(parseColour(initial)));
  const [field, setField] = useState<{ key: string; text: string; valid: boolean } | null>(null);
  const rgb = toRGB(hsv);
  const hex = toHex(rgb).toUpperCase();
  const [h, s, v] = hsv;
  function update(next: Hsv) {
    setField(null);
    setHsv(next);
  }
  function pick(value: string) {
    update(toHSV(parseColour(value), h));
  }
  function setPosition(e: PointerEvent<HTMLDivElement>) {
    const rect = e.currentTarget.getBoundingClientRect();
    const percent = (x: number) => Math.max(0, Math.min(100, x * 100));
    update([h, percent((e.clientX - rect.left) / rect.width), percent((rect.bottom - e.clientY) / rect.height)]);
  }
  const native = zh ? "系统拾色器" : "System picker";
  return <form className="colour-picker" onSubmit={e => {
    e.preventDefault();
    if (!field || field.valid) onApply(rgb);
  }}>
    <div className="colour-picker__plane" style={{ backgroundColor: `hsl(${h} 100% 50%)` }} aria-hidden="true"
      onPointerDown={e => {
        if (!e.isPrimary || e.button !== 0) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        setPosition(e);
      }}
      onPointerMove={e => { if (e.currentTarget.hasPointerCapture(e.pointerId)) setPosition(e); }}>
      <i style={{ left: s + "%", bottom: v + "%", background: hex }} />
    </div>
    <input className="colour-picker__hue" type="range" min="0" max="360" value={h} step="any"
      aria-label={zh ? "色相" : "Hue"} onChange={e => update([Number(e.target.value), s, v])} />
    <div className="colour-picker__row">
      <label htmlFor="picker-hex">HEX</label>
      <input id="picker-hex" value={field?.key === "HEX" ? field.text : hex}
        autoComplete="off" spellCheck={false} maxLength={7} aria-invalid={field?.key === "HEX" && !field.valid}
        onBlur={() => { if (field?.valid) setField(null); }}
        onChange={e => {
          const text = e.target.value;
          const valid = /^#?[a-fA-F0-9]{6}$/.test(text);
          if (valid) pick(text);
          setField({ key: "HEX", text, valid });
        }} />
      <label className="colour-picker__native" title={native}>
        <WorkspaceIcon name="picker" size={14} />
        <input type="color" aria-label={native} value={hex} onChange={e => pick(e.target.value)} />
      </label>
      <span className="colour-picker__preview" aria-hidden="true" style={{ background: `linear-gradient(90deg, ${initial} 50%, ${hex} 50%)` }} />
    </div>
    {(["RGB", "HSV"] as const).map(mode => {
      const channels = mode === "RGB" ? rgb : hsv;
      return <div key={mode} className="colour-picker__row">
        <span>{mode}</span>
        {channels.map((value, index) => {
          const key = mode[index];
          const max = mode === "RGB" ? 255 : index === 0 ? 360 : 100;
          return <label key={key} className="colour-picker__number">{key}
            <input type="number" min={0} max={max} step={1} aria-label={key}
              aria-invalid={field?.key === key && !field.valid}
              value={field?.key === key ? field.text : Math.round(value)}
              onBlur={() => { if (field?.valid) setField(null); }}
              onChange={e => {
                const text = e.target.value;
                const n = Number(text);
                const valid = !!text && n >= 0 && n <= max && Number.isInteger(n);
                setField({ key, text, valid });
                if (!valid) return;
                const next = [...channels] as Rgb | Hsv;
                next[index] = n;
                setHsv(mode === "RGB" ? toHSV(next, h) : next);
              }} />
          </label>;
        })}
      </div>;
    })}
    {recent.length > 0 && <div className="colour-picker__recents" role="group" aria-label={zh ? "最近使用" : "Recent colours"}>
      <span>{zh ? "最近使用" : "Recent"}</span>
      {recent.map(value => <button key={value} type="button" aria-label={value.toUpperCase()} title={value.toUpperCase()}
        style={{ background: value }} aria-pressed={hex === value.toUpperCase()} onClick={() => pick(value)} />)}
    </div>}
    <button type="submit" className="colour-picker__apply" disabled={field?.valid === false}>{zh ? "应用" : "Apply"}</button>
  </form>;
}
