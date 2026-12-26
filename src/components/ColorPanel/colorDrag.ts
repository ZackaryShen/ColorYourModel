import { useCallback, useEffect, useRef, type PointerEvent, type MouseEvent } from "react";

export interface ColorDragEvent {
  phase: "start" | "move" | "drop" | "cancel";
  clientX: number;
  clientY: number;
  color: string;
  colorIndex: number;
}

type Listener = (event: ColorDragEvent) => void;
const listeners = new Set<Listener>();
export function subscribeColorDrag(listener: Listener) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

// Native drag/drop belongs to Tauri's file importer. Keep canvas gestures local.
export function useColorDrag() {
  const pending = useRef<{ id: number; data: ColorDragEvent; started: boolean } | null>(null);
  const ghost = useRef<HTMLSpanElement>(null);
  const suppressClick = useRef(false);
  const frame = useRef<number | null>(null);

  // At most one canvas hit test per frame. Start and release stay synchronous.
  function preview() {
    frame.current = null;
    const drag = pending.current;
    if (!drag?.started) return;
    const { clientX, clientY, color } = drag.data;
    if (ghost.current) {
      ghost.current.hidden = false;
      ghost.current.style.background = color;
      ghost.current.style.transform = `translate3d(${clientX + 10}px,${clientY + 10}px,0)`;
    }
    listeners.forEach(fn => fn(drag.data));
  }

  function finish(phase: "drop" | "cancel") {
    const drag = pending.current;
    pending.current = null;
    if (!drag?.started) return;
    if (frame.current !== null) cancelAnimationFrame(frame.current);
    frame.current = null;
    if (ghost.current) ghost.current.hidden = true;
    listeners.forEach(fn => fn({ ...drag.data, phase }));
  }

  useEffect(() => {
    const cancel = () => finish("cancel");
    function escape(e: KeyboardEvent) {
      if (!pending.current || e.key !== "Escape") return;
      e.preventDefault();
      e.stopImmediatePropagation();
      suppressClick.current = true;
      cancel();
    }
    window.addEventListener("blur", cancel);
    window.addEventListener("keydown", escape, true);
    return () => {
      cancel();
      window.removeEventListener("blur", cancel);
      window.removeEventListener("keydown", escape, true);
    };
  }, []);

  const bindings = useCallback((color: string, colorIndex: number) => {
    return {
      onPointerDown(e: PointerEvent) {
        if (e.button !== 0 || !e.isPrimary || pending.current) return;
        suppressClick.current = false;
        e.currentTarget.setPointerCapture?.(e.pointerId);
        pending.current = { id: e.pointerId, started: false,
          data: { phase: "start", clientX: e.clientX, clientY: e.clientY, color, colorIndex } };
      },
      onPointerMove(e: PointerEvent) {
        const drag = pending.current;
        if (!drag || drag.id !== e.pointerId) return;
        if (!drag.started && Math.hypot(e.clientX - drag.data.clientX, e.clientY - drag.data.clientY) < 6) return;
        drag.data = { ...drag.data, phase: drag.started ? "move" : "start", clientX: e.clientX, clientY: e.clientY };
        drag.started = suppressClick.current = true;
        if (drag.data.phase === "start") preview();
        else if (frame.current === null) frame.current = requestAnimationFrame(preview);
      },
      onPointerUp(e: PointerEvent) {
        const drag = pending.current;
        if (!drag || drag.id !== e.pointerId) return;
        drag.data = { ...drag.data, clientX: e.clientX, clientY: e.clientY };
        finish("drop");
      },
      onLostPointerCapture(e: PointerEvent) { if (pending.current?.id === e.pointerId) finish("cancel"); },
      onPointerCancel(e: PointerEvent) { if (pending.current?.id === e.pointerId) finish("cancel"); },
      onClickCapture(e: MouseEvent) {
        if (suppressClick.current && e.detail !== 0) {
          e.preventDefault();
          e.stopPropagation();
        }
      },
    };
  }, []);
  return { bindings, ghost };
}
