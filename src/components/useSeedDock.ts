import { useLayoutEffect, useRef, useState, type PointerEvent, type RefObject } from "react";

type Point = { x: number; y: number };
const key = "cym.seedPanel.viewportPosition";
const gap = 12;

function readPosition(): Point | null {
  try {
    const p = JSON.parse(localStorage.getItem(key) ?? "null");
    return Number.isFinite(p?.x) && Number.isFinite(p?.y) ? p : null;
  } catch {
    return null;
  }
}

export function useSeedDock(viewport?: RefObject<HTMLDivElement>) {
  const panel = useRef<HTMLDivElement>(null);
  const position = useRef<Point | null>(null);
  const drag = useRef<{ id: number; start: Point; offset: Point; moved: boolean; previous: Point | null } | null>(null);
  const [floating, setFloating] = useState(false);

  function place(next: Point | null) {
    const el = panel.current;
    const area = viewport?.current;
    if (!el || !area) return;
    position.current = next;
    setFloating(!!next);
    if (!next) {
      el.removeAttribute("data-floating");
      for (const name of ["left","top","max-height","max-width"]) el.style.removeProperty(name);
      return;
    }
    const bounds = area.getBoundingClientRect();
    el.dataset.floating = "true";
    el.style.maxWidth = Math.max(0,bounds.width-2*gap) + "px";
    el.style.maxHeight = Math.max(0,bounds.height-2*gap) + "px";
    const x = Math.max(gap,Math.min(next.x,bounds.width-el.offsetWidth-gap));
    const y = Math.max(gap,Math.min(next.y,bounds.height-el.offsetHeight-gap));
    el.style.left = bounds.left+x+"px";
    el.style.top = bounds.top+y+"px";
  }

  useLayoutEffect(() => {
    const el = panel.current;
    const area = viewport?.current;
    if (!el || !area) return;
    place(readPosition());
    const resize = () => { if (position.current) place(position.current); };
    const observer = new ResizeObserver(resize);
    observer.observe(el);
    observer.observe(area);
    window.addEventListener("resize",resize);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize",resize);
    };
  },[viewport]);

  function save(next: Point | null) {
    place(next);
    try {
      if (next) localStorage.setItem(key,JSON.stringify(next));
      else localStorage.removeItem(key);
    } catch {}
  }

  function start(e: PointerEvent<HTMLDivElement>) {
    if (e.button !== 0 || !e.isPrimary || (e.target as Element).closest("button") || !viewport?.current) return;
    const box = e.currentTarget.getBoundingClientRect();
    drag.current = {id:e.pointerId, start:{x:e.clientX,y:e.clientY},
      offset:{x:e.clientX-box.left,y:e.clientY-box.top}, moved:false,previous:position.current};
    e.currentTarget.setPointerCapture(e.pointerId);
    e.preventDefault();
  }

  function move(e: PointerEvent<HTMLDivElement>) {
    const d = drag.current;
    const rect = viewport?.current?.getBoundingClientRect();
    if (!d || !rect || d.id !== e.pointerId) return;
    if (!d.moved && Math.hypot(e.clientX-d.start.x,e.clientY-d.start.y)<5) return;
    d.moved = true;
    if (e.clientX >= rect.right) return;
    place({ x:e.clientX-rect.left-d.offset.x, y:e.clientY-rect.top-d.offset.y });
  }

  function end(e: PointerEvent<HTMLDivElement>) {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) return;
    drag.current = null;
    if (!d.moved) return;
    if (e.type !== "pointerup") return place(d.previous);
    const area = viewport?.current?.getBoundingClientRect();
    const box = panel.current?.getBoundingClientRect();
    if (!area || !box || e.clientX >= area.right) return save(null);
    save({ x:box.left-area.left,y:box.top-area.top });
  }

  const reset = () => save(null);
  return { panel, floating, reset, handle: {
    onPointerDown:start, onPointerMove:move, onPointerUp:end, onLostPointerCapture:end, onPointerCancel:end,
    onDoubleClick:(e: React.MouseEvent) => { if (!(e.target as Element).closest("button")) reset(); },
  }};
}
