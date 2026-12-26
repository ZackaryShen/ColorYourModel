import { useEffect, useState } from "react";

const layerSelector = 'dialog[open], [aria-modal="true"], [role="dialog"], [role="alertdialog"], [role="menu"], .viewport-display-popup';
const editable = 'textarea, select, input:not([type="checkbox"]):not([type="radio"]):not([type="range"]), [contenteditable]:not([contenteditable="false"])';

function workspaceOccupied() {
  if (document.hidden || document.activeElement?.matches(editable)) return true;
  return Array.from(document.querySelectorAll(layerSelector)).some(
    el => !el.closest('[hidden], [aria-hidden="true"], dialog:not([open])'),
  );
}

/** Some editors and menus own their open state below App. Wait for them to close. */
export function useGuideOccupied(enabled: boolean) {
  // Start closed until the first DOM check. A replay can be requested while a
  // menu opened during the disabled period, when no observer was installed.
  const [occupied, setOccupied] = useState(true);
  useEffect(() => {
    if (!enabled) {
      setOccupied(true);
      return;
    }
    let dragging = false;
    let inactive = false;
    const sync = () => setOccupied(dragging || inactive || workspaceOccupied());
    const down = (event: PointerEvent) => {
      if (event.target instanceof Element && event.target.closest(".workspace-viewport")) {
        dragging = true;
        sync();
      }
    };
    const up = () => { dragging = false; sync(); };
    const blur = () => { inactive = true; dragging = false; sync(); };
    const focus = () => { inactive = false; sync(); };
    const observer = new MutationObserver(records => {
      const layerChanged = records.some(record =>
        record.type === "attributes" ||
        [...record.addedNodes, ...record.removedNodes].some(node =>
          node instanceof Element && (node.matches(layerSelector) || node.querySelector(layerSelector))),
      );
      if (layerChanged) sync();
    });
    observer.observe(document.body, {
      subtree: true, childList: true, attributes: true, attributeFilter: ["open", "aria-modal", "hidden"],
    });
    document.addEventListener("visibilitychange", sync);
    document.addEventListener("focusin", sync);
    document.addEventListener("focusout", sync);
    document.addEventListener("pointerdown", down, true);
    window.addEventListener("pointerup", up, true);
    window.addEventListener("pointercancel", up, true);
    window.addEventListener("blur", blur);
    window.addEventListener("focus", focus);
    sync();
    return () => {
      observer.disconnect();
      document.removeEventListener("visibilitychange", sync);
      document.removeEventListener("focusin", sync);
      document.removeEventListener("focusout", sync);
      document.removeEventListener("pointerdown", down, true);
      window.removeEventListener("pointerup", up, true);
      window.removeEventListener("pointercancel", up, true);
      window.removeEventListener("blur", blur);
      window.removeEventListener("focus", focus);
    };
  }, [enabled]);
  return enabled && occupied;
}
