import { useAppStore } from "../store/appStore";

/** Keep model shortcuts out of text editing, IME and modal interactions. */
export function listenViewportKeydown(handler: (event: KeyboardEvent) => void): () => void {
  const listener = (event: KeyboardEvent) => {
    const state = useAppStore.getState();
    if (state.isLoading || state.importBusy || state.saveBusy || state.pendingImportPath || state.pendingCloseTabId != null) return;
    if (event.repeat || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    const target = event.target;
    if (target instanceof Element && target.closest('textarea, select, [contenteditable]:not([contenteditable="false"])')) return;
    if (target instanceof HTMLInputElement) {
      // Tool letters stay available after a pointer adjustment. The control owns navigation and activation.
      if (!["checkbox", "radio", "range"].includes(target.type) || !/^[a-z?]$/i.test(event.key)) return;
    }
    if (event.key === "Enter" && target instanceof Element && target.closest('button, a[href], [role="button"], [role="tab"]')) return;
    if (document.querySelector('[aria-modal="true"], [role="menu"], [role="dialog"], dialog[open]')) return;
    handler(event);
  };
  window.addEventListener('keydown', listener);
  return () => window.removeEventListener('keydown', listener);
}
