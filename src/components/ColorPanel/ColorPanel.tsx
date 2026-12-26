import { queueHistoryAction } from "../../hooks/useHistory";
import { memo, useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { createPortal } from "react-dom";
import { useT } from "../../i18n";
import { useAppStore } from "../../store/appStore";
import { useTauriCommand, type PaintSourceGroup } from "../../hooks/useTauriCommand";
import { AMS_PALETTE, PaintTool, type UsedColorEntry } from "../../types/mesh";
import { captureTabOwnership, isCurrentTabOwnership, isCurrentTabResult } from "../../utils/tabCommand";
import { gradientRamp, toHex } from "../../utils/colorFormat";
import { condenseUsedColours } from "../../utils/usedColours";
import { appendCurrentStop, GradientEditor } from "../BrushSettings/GradientSettings";
import { isGradientTool, MAX_GRADIENT_STOPS } from "../../utils/gradientPaint";
import { WorkspaceIcon } from "../WorkspaceIcon";
import { OptionsPopover } from "./OptionsPopover";
import { ReplaceColourSection } from "./ReplaceColourSection";
import { useColorDrag } from "./colorDrag";
import { ColourPicker } from "./ColourPicker";
import { parseColour } from "./colourMath";
import "./colorPanel.css";

type RGBA = UsedColorEntry["color"];
type Panel = "used" | "manage" | "picker" | "ramp";
const zhNames: Record<string, string> = {
  White: "白色", Black: "黑色", Red: "红色", Orange: "橙色", Yellow: "黄色", Green: "绿色",
  Cyan: "青色", Blue: "蓝色", Purple: "紫色", Pink: "粉色", Brown: "棕色", Gray: "灰色",
  Silver: "银色", Gold: "金色", "Desert Tan": "沙褐色",
};

function checkColour(rgb: number[]) {
  const [red, green, blue] = rgb.map(value => {
    const channel = value / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  const luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue;
  return (luminance + 0.05) / 0.05 > 1.05 / (luminance + 0.05) ? "#000" : "#fff";
}

const AmsSwatches = memo(function AmsSwatches({ selected, onSelect, drag }: {
  selected: RGBA | null;
  onSelect: (colour: RGBA) => void;
  drag?: ReturnType<typeof useColorDrag>["bindings"];
}) {
  const t = useT();
  const zh = useAppStore(s => s.language === "zh");
  const [focused, setFocused] = useState<number | null>(null);
  const [hover, setHover] = useState<number | null>(null);
  const tooltips = useAppStore(s => s.tooltipsEnabled);
  const filaments = useAppStore(s => s.lastExportSelection?.filamentNames);
  const canFill = useAppStore(s => !!s.meshData?.segments.length && !s.meshData.texturePainting);
  const tipId = useId();
  const pointed = drag ? hover : null;
  const materials = [...new Set(filaments?.filter(Boolean))].join(zh ? "、" : ", ");
  const selectedIndex = selected ? AMS_PALETTE.findIndex(entry => toHex(entry.color) === toHex(selected)) : -1;
  const tabStop = focused ?? Math.max(0, selectedIndex);
  return <div className="colour-dock__swatches" role="group" aria-label={t("color.amsPalette")}
    onMouseLeave={() => setHover(null)}
    onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) { setFocused(null); setHover(null); } }}>
    {drag && selectedIndex >= 0 && <i aria-hidden="true" className="colour-dock__ring"
      data-distance={pointed === null ? null : selectedIndex - pointed}
      style={{ "--selected": selectedIndex } as CSSProperties} />}
    {AMS_PALETTE.map(({ name, color }, index) => {
      const hex = toHex(color);
      const active = index === selectedIndex;
      const label = zh ? zhNames[name] ?? name : name;
      const showTip = tooltips && pointed === index;
      const distance = pointed === null ? null : index - pointed;
      return <button type="button" key={name} aria-label={label} aria-pressed={active}
        title={drag ? undefined : `${label} · ${hex.toUpperCase()}`} aria-describedby={showTip ? tipId : undefined}
        {...drag?.(hex.toUpperCase(), index)}
        className="colour-dock__swatch" data-distance={distance}
        style={{ "--pigment": hex, color: active ? checkColour(color) : undefined } as CSSProperties}
        tabIndex={index === tabStop ? 0 : -1} onFocus={e => {
          setFocused(index);
          if (e.currentTarget.matches(":focus-visible")) setHover(index);
        }}
        onMouseEnter={e => { if (!e.buttons) setHover(index); }}
        onMouseDown={() => setHover(null)}
        onKeyDown={event => {
          if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
          if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
          event.preventDefault();
          const direction = event.key === "ArrowRight" ? 1 : -1;
          const next = (index + direction + AMS_PALETTE.length) % AMS_PALETTE.length;
          const buttons = event.currentTarget.parentElement?.querySelectorAll("button");
          buttons?.[next].focus();
        }}
        onClick={() => onSelect([...color, 255])}>
        <i className="colour-dock__pigment" aria-hidden="true">
          {active && <span><WorkspaceIcon name="check" size={13} /></span>}
        </i>
        {showTip && <span id={tipId} role="tooltip" className="colour-dock__tip">
          <strong>{label} <code>{hex.toUpperCase()}</code></strong>
          {materials && <span>{zh ? "上次导出耗材" : "Last export"} · {materials}</span>}
          {canFill && <span>{zh ? "拖到模型分区即可填色" : "Drag to fill a region"}</span>}
        </span>}
      </button>;
    })}
  </div>;
});

function CompactColour({ id, zh }: { id: string; zh: boolean }) {
  const current = useAppStore(s => s.currentColor);
  const gradient = useAppStore(s => s.gradientEnabled && isGradientTool(s.activeTool) && !s.meshData?.texturePainting);
  const stops = useAppStore(s => s.gradientStops);
  const hex = toHex(current).toUpperCase();
  const count = zh ? `渐变 · ${stops.length} 色` : `Gradient · ${stops.length} stops`;
  return <>
    <i className="colour-dock__chip" data-gradient={gradient} aria-hidden="true"
      style={{ background: gradient ? gradientRamp(stops) : hex }} />
    <span id={id} className={gradient ? "colour-dock__gradient-name" : "colour-dock__hex"}>
      <span className="visually-hidden">{zh ? "当前色" : "Current colour"} </span>
      {gradient ? count : hex}
    </span>
  </>;
}

export function ColorPanel() {
  const t = useT();
  const zh = useAppStore(s => s.language === "zh");
  const collapsed = useAppStore(s => s.paletteCollapsed);
  const setCollapsed = useAppStore(s => s.setPaletteCollapsed);
  const currentHex = useAppStore(s => toHex(s.currentColor));
  const [recent, setRecent] = useState<string[]>([]);
  const lastHex = useRef(currentHex);
  useEffect(() => {
    const previous = lastHex.current;
    if (previous === currentHex) return;
    lastHex.current = currentHex;
    setRecent(list => [previous, ...list.filter(value => value !== previous && value !== currentHex)].slice(0, 8));
  }, [currentHex]);
  const surface = useRef<HTMLSpanElement>(null);
  const previousSurface = useRef<DOMRect | null>(null);
  // The viewport gets its final size at once. Only the plate behind the controls morphs.
  useLayoutEffect(() => {
    const before = previousSurface.current;
    previousSurface.current = null;
    const plate = surface.current;
    if (!before || !plate || document.documentElement.dataset.motion !== "full") return;
    const after = plate.getBoundingClientRect();
    if (!after.width || !after.height) return;
    plate.style.setProperty("--dock-sx", String(before.width / after.width));
    plate.style.setProperty("--dock-sy", String(before.height / after.height));
    plate.style.setProperty("--dock-y", (before.y + before.height / 2 - after.y - after.height / 2) + "px");
    plate.dataset.morph = "true";
    const finish = () => { delete plate.dataset.morph; };
    plate.addEventListener("animationcancel", finish, { once: true });
    return () => plate.removeEventListener("animationcancel", finish);
  }, [collapsed]);

  function togglePalette() {
    if (document.documentElement.dataset.motion === "full") previousSurface.current = surface.current?.getBoundingClientRect() ?? null;
    setCollapsed(!collapsed);
  }

  const contentId = useId();
  const colourId = useId();
  const expandLabel = zh ? "展开色板" : "Expand palette";
  const collapseLabel = zh ? "收起色板" : "Collapse palette";
  const label = collapsed ? expandLabel : collapseLabel;

  return (
    <section className="colour-dock" data-collapsed={collapsed} aria-label={t("color.title")}>
      <span aria-hidden="true" key={String(collapsed)} className="colour-dock__surface" ref={surface}
        onAnimationEnd={event => { delete event.currentTarget.dataset.morph; }} />
      <button type="button" className="colour-dock__disclosure"
        aria-label={label} title={label} aria-expanded={!collapsed} aria-controls={contentId}
        aria-describedby={collapsed ? colourId : undefined} onClick={togglePalette}>
        {collapsed && <>
          <CompactColour id={colourId} zh={zh} />
          <span className="colour-dock__expand-label">{expandLabel}</span>
        </>}
        <WorkspaceIcon name="chevron" size={14} className="colour-dock__chevron" />
      </button>
      <div id={contentId} className="colour-dock__contents" hidden={collapsed}>
        {!collapsed && <ExpandedPalette recent={recent} />}
      </div>
    </section>
  );
}

function ExpandedPalette({ recent }: { recent: string[] }) {
  const t = useT();
  const zh = useAppStore(s => s.language === "zh");
  const current = useAppStore(s => s.currentColor);
  const setCurrent = useAppStore(s => s.setCurrentColor);
  const setUsedHover = useAppStore(s => s.setUsedColourHover);
  const setSourceHover = useAppStore(s => s.setPaintSourceHoverFaces);
  const faceColors = useAppStore(s => s.meshData?.faceColors);
  const texturePlate = useAppStore(s => Boolean(s.meshData?.texturePainting));
  const historyVersion = useAppStore(s => s.historyVersion);
  const { usedColors, paintSourceGroups, replacePaintSource, paintSourceFaces } = useTauriCommand();
  const [used, setUsed] = useState<UsedColorEntry[]>([]);
  const [groups, setGroups] = useState<PaintSourceGroup[]>([]);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [selected, setSelected] = useState<RGBA | null>(null);
  const [repaintTo, setRepaintTo] = useState<RGBA | null>(null);
  const [repainting, setRepainting] = useState(false);
  const [replaceOpen, setReplaceOpen] = useState(false);
  const hoverRequest = useRef(0);
  const usedButton = useRef<HTMLButtonElement>(null);
  const manageButton = useRef<HTMLButtonElement>(null);
  const pickerButton = useRef<HTMLInputElement>(null);
  const rampButton = useRef<HTMLButtonElement>(null);
  const gradient = useAppStore(s => s.gradientEnabled && isGradientTool(s.activeTool) && !s.meshData?.texturePainting);
  const stops = useAppStore(s => s.gradientStops);
  const editLabel = zh ? "编辑渐变" : "Edit gradient";
  const appendLabel = zh ? "在渐变末尾添加当前色" : "Append current colour to gradient";
  useEffect(() => { if (!gradient && panel === "ramp") setPanel(null); }, [gradient, panel]);
  const { ghost, bindings } = useColorDrag();
  const hex = toHex(current);
  const usedTitle = t("color.usedColors");
  const manageTitle = zh ? "颜色管理" : "Manage colours";
  const customLabel = zh ? "自选颜色" : "Custom colour";

  // Keep whole-model colour queries off the painting path.
  useEffect(() => {
    if (!faceColors || (panel !== "used" && panel !== "manage")) return;
    let active = true;
    const timer = setTimeout(() => {
      if (panel === "used" || replaceOpen) void usedColors().then(result => {
        if (active && result && isCurrentTabResult(result)) setUsed(condenseUsedColours(result));
      });
      if (panel === "manage") void paintSourceGroups().then(result => {
        if (active && isCurrentTabResult(result)) setGroups(result);
      });
    }, 0);
    return () => {
      active = false;
      clearTimeout(timer);
      ++hoverRequest.current;
      setSourceHover(null);
      setUsedHover(null);
    };
    // The command hooks capture current tab state on invocation.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [faceColors, historyVersion, panel, replaceOpen, setSourceHover, setUsedHover]);

  useEffect(() => {
    setSelected(null);
    setRepaintTo(null);
    setReplaceOpen(false);
    setGroups([]);
    setUsed([]);
    if (!faceColors) setPanel(null);
  }, [faceColors]);

  function openPanel(next: Panel | null) {
    ++hoverRequest.current;
    setSourceHover(null);
    setUsedHover(null);
    setSelected(null);
    setRepaintTo(null);
    setReplaceOpen(false);
    setPanel(next);
  }

  async function highlight(group: PaintSourceGroup | null) {
    const request = ++hoverRequest.current;
    setSourceHover(null);
    if (!group) return;
    const faces = await paintSourceFaces(group);
    if (faces && request === hoverRequest.current && isCurrentTabResult(faces)) setSourceHover(faces);
  }

  async function repaint() {
    if (!selected || !repaintTo || repainting) return;
    const owner = captureTabOwnership();
    setRepainting(true);
    try {
      await queueHistoryAction(async () => {
        const result = await replacePaintSource(selected, repaintTo);
        if (!isCurrentTabOwnership(owner) || !result || !isCurrentTabResult(result)) return;
        const store = useAppStore.getState();
        if (result.updatedFaces.length > 0) {
          store.setPendingPaintResult({ faces: result.updatedFaces, colors: result.updatedColors });
          store.setStatusMessage(t("color.replacedSource", result.updatedFaces.length));
        } else {
          store.setStatusMessage(t("color.repaintNone"));
        }
        ++hoverRequest.current;
        setSourceHover(null);
        setSelected(null);
        setRepaintTo(null);
      });
    } finally {
      setRepainting(false);
    }
  }

  const showUsed = used.length > 0 && !(used.length === 1 && used[0].isDefault);
  return (
    <>
      {createPortal(<span hidden aria-hidden="true" className="colour-dock__ghost" ref={ghost} />, document.body)}
      {gradient && <>
        <button ref={rampButton} type="button" className="colour-dock__ramp"
          aria-haspopup="dialog" aria-label={editLabel} aria-expanded={panel === "ramp"}
          title={editLabel} onClick={() => openPanel(panel === "ramp" ? null : "ramp")}>
          <i style={{background:gradientRamp(stops)}}/>
          <span>{zh ? "渐变 · " + stops.length + " 色" : stops.length + " stops"}</span>
        </button>
        {panel === "ramp" && <OptionsPopover above title={t("gradient.stops")} trigger={rampButton} onClose={() => openPanel(null)}>
          <GradientEditor/>
        </OptionsPopover>}
      </>}
      <label className="colour-dock__current" title={customLabel}>
        <input type="color" value={hex} aria-label={customLabel} ref={pickerButton}
          {...bindings(hex.toUpperCase(), -1)} aria-expanded={panel === "picker"} aria-haspopup="dialog"
          onClick={e => { e.preventDefault(); openPanel(panel === "picker" ? null : "picker"); }}
          onChange={e => setCurrent([...parseColour(e.target.value), 255])} />
        <span className="colour-dock__value"><small>{gradient ? zh ? "单色" : "Solid" : zh ? "当前色" : "Current colour"}</small><b>{hex.toUpperCase()}</b></span>
        <WorkspaceIcon name="picker" size={13} />
      </label>
      {gradient && <button type="button" className="colour-dock__append" disabled={stops.length >= MAX_GRADIENT_STOPS}
        title={stops.length >= MAX_GRADIENT_STOPS ? (zh ? "已达到节点上限" : "Maximum stops reached") : appendLabel}
        aria-label={appendLabel} onClick={appendCurrentStop}><WorkspaceIcon name="plus" size={16}/></button>}
      {panel === "picker" && <OptionsPopover above title={customLabel} trigger={pickerButton} onClose={() => openPanel(null)}>
        <ColourPicker initial={hex} recent={recent} zh={zh} onApply={rgb => {
          setCurrent([...rgb, 255]);
          openPanel(null);
          pickerButton.current?.focus({ preventScroll: true });
        }} />
      </OptionsPopover>}
      <div className="colour-dock__strip">
        <span title={t("color.amsPalette")}>AMS</span>
        <AmsSwatches selected={current} onSelect={setCurrent} drag={bindings} />
      </div>
      <div className="colour-dock__actions">
        <button ref={usedButton} title={usedTitle} aria-label={usedTitle} type="button" disabled={!faceColors} aria-haspopup="dialog" aria-expanded={panel === "used"}
          onClick={() => openPanel(panel === "used" ? null : "used")}><WorkspaceIcon name="swatches" /><span className="colour-dock__manage-label">{usedTitle}</span></button>
        <button ref={manageButton} title={manageTitle} aria-label={manageTitle} type="button" disabled={!faceColors} aria-haspopup="dialog" aria-expanded={panel === "manage"}
          onClick={() => openPanel(panel === "manage" ? null : "manage")}><WorkspaceIcon name="sliders" /><span className="colour-dock__manage-label">{manageTitle}</span></button>
      </div>
      {(panel === "used" || panel === "manage") && faceColors && <OptionsPopover above title={panel === "used" ? usedTitle : manageTitle}
        trigger={panel === "used" ? usedButton : manageButton} onClose={() => openPanel(null)}>
        {panel === "used" ? (
          showUsed ? <div className="colour-dock__list">
            {used.map(entry => {
              const value = toHex(entry.color);
              const text = t(entry.isDefault ? "color.usedDefaultTooltip" : "color.usedTooltip", value.toUpperCase(), entry.faces.toLocaleString(), entry.regions);
              const locate = () => setUsedHover([entry.color[0], entry.color[1], entry.color[2]]);
              return <button type="button" key={value} title={text} aria-pressed={value === hex}
                onMouseEnter={locate} onMouseLeave={() => setUsedHover(null)} onFocus={locate} onBlur={() => setUsedHover(null)}
                onClick={() => setCurrent([entry.color[0], entry.color[1], entry.color[2], 255])}>
                <i aria-hidden="true" style={{ backgroundColor: value }} />{text}
              </button>;
            })}
          </div> : <p>{zh ? "当前模型还没有已用颜色。" : "This model has no painted colours yet."}</p>
        ) : <>
          <h3>{t("color.paintColours")}</h3>
          {groups.length === 0 && <p>{zh ? "当前模型还没有可复用的笔迹。" : "This model has no reusable strokes yet."}</p>}
          <div className="colour-dock__list">
            {groups.map(group => {
              const gradient = "stops" in group;
              const colour = gradient ? group.stops.map(toHex).join(" → ") : toHex(group.source);
              const label = t(gradient ? "color.gradientPaintTooltip" : "color.paintTooltip", colour.toUpperCase(), group.faces.toLocaleString());
              const active = !gradient && selected !== null && selected.join() === group.source.join();
              return <button type="button" key={colour} title={gradient && texturePlate ? t("gradient.textureUnavailable") : label}
                disabled={gradient && texturePlate} aria-label={label} aria-pressed={active}
                onMouseEnter={() => void highlight(group)} onMouseLeave={() => void highlight(null)}
                onFocus={() => void highlight(group)} onBlur={() => void highlight(null)}
                onClick={() => {
                  if (gradient) {
                    const store = useAppStore.getState();
                    if (store.activeTool !== PaintTool.Fill) store.setActiveTool(PaintTool.Brush);
                    store.setGradientStops(group.stops);
                    store.setGradientEnabled(true);
                    openPanel(null);
                  } else {
                    setSelected(active ? null : group.source);
                    setRepaintTo(null);
                  }
                }}>
                <i aria-hidden="true" style={{ background: gradient ? gradientRamp(group.stops) : colour }} />
                <span>{colour.toUpperCase()}</span><small>{group.faces.toLocaleString()} {zh ? "面" : "faces"}</small>
              </button>;
            })}
          </div>
          {selected && <div className="colour-dock__repaint">
            <p>{t("color.repaintHint")}</p>
            <AmsSwatches selected={repaintTo} onSelect={setRepaintTo} />
            <button type="button" className="colour-dock__apply" disabled={!repaintTo || repainting} onClick={() => void repaint()}>
              {repainting ? "…" : t("color.repaintApply")}
            </button>
            <small>{t("color.repaintNote")}</small>
          </div>}
          <button type="button" className="colour-dock__replace-trigger" aria-expanded={replaceOpen} onClick={() => setReplaceOpen(!replaceOpen)}>
            {t("replace.title")} <span aria-hidden="true">{replaceOpen ? "▴" : "▾"}</span>
          </button>
          {replaceOpen && <ReplaceColourSection used={used} />}
        </>}
      </OptionsPopover>}
    </>
  );
}
