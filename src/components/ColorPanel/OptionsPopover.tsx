import { useEffect, useRef, type ReactNode, type RefObject } from "react";
import { useT } from "../../i18n";
import { WorkspaceIcon } from "../WorkspaceIcon";
import "./optionsPopover.css";

interface Props {
  title: string;
  onClose: () => void;
  trigger: RefObject<HTMLElement>;
  children: ReactNode;
  above?: boolean;
}

/** The owning strip anchors the panel; opening it never resizes the canvas. */
export function OptionsPopover({ title, onClose, trigger, children, above = false }: Props) {
  const t = useT();
  const panel = useRef<HTMLElement>(null);
  const close = useRef(onClose);
  close.current = onClose;

  useEffect(() => {
    panel.current?.focus({ preventScroll: true });
    function outside(event: Event) {
      const target = event.target;
      if (!(target instanceof Node)) return;
      // A label forwards its click after pointerdown. Treat it as part of the trigger.
      const control = trigger.current;
      if (control instanceof HTMLInputElement && Array.from(control.labels ?? []).some(label => label.contains(target))) return;
      if (!panel.current?.contains(target) && !control?.contains(target)) close.current();
    }
    function escape(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.isComposing || document.querySelector('[aria-modal="true"],dialog[open]')) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      close.current();
      trigger.current?.focus({ preventScroll: true });
    }
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("focusin", outside);
    window.addEventListener("keydown", escape, true);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("focusin", outside);
      window.removeEventListener("keydown", escape, true);
    };
  }, [trigger]);

  return (
    <section ref={panel} className={`options-popover ${above ? "opens-above" : ""}`} role="dialog" aria-label={title} tabIndex={-1}
      onKeyDown={event => event.stopPropagation()}>
      <header>
        <strong>{title}</strong>
        <button type="button" aria-label={t("about.close")} onClick={() => {
          onClose();
          trigger.current?.focus({ preventScroll: true });
        }}><WorkspaceIcon name="close" size={15}/></button>
      </header>
      {children}
    </section>
  );
}
