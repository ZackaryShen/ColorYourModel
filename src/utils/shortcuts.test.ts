import { afterEach, describe, expect, it, vi } from "vitest";
import { useAppStore } from "../store/appStore";
import { commandForKey, shortcutLabel, type ShortcutPlatform } from "./shortcuts";
import { listenViewportKeydown } from "./viewportKeyboard";

function key(key: string, flags: KeyboardEventInit = {}) {
  return new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...flags });
}

describe.each(["mac", "windows", "linux"] as const)("%s workspace shortcuts", platform => {
  const mod = platform === "mac" ? { metaKey: true } : { ctrlKey: true };
  it("matches the displayed commands and both existing redo bindings", () => {
    expect(commandForKey(key("o", mod), platform)).toBe("import");
    expect(commandForKey(key("s", mod), platform)).toBe("save");
    expect(commandForKey(key("s", { ...mod, shiftKey: true }), platform)).toBe("saveAs");
    expect(commandForKey(key("e", { ...mod, shiftKey: true }), platform)).toBe("export");
    expect(commandForKey(key("z", mod), platform)).toBe("undo");
    expect(commandForKey(key("z", { ...mod, shiftKey: true }), platform)).toBe("redo");
    expect(commandForKey(key("y", mod), platform)).toBe("redo");
    expect(commandForKey(key("l", { ...mod, shiftKey: true }), platform)).toBe("debugLog");
    expect(commandForKey(key("o", { ...mod, altKey: true }), platform)).toBeUndefined();
    expect(commandForKey(key("o", { ctrlKey: true, metaKey: true }), platform)).toBeUndefined();
  });
  it("shows the native redo binding and actual wheel modifier", () => {
    const redo: Record<ShortcutPlatform, string> = { mac: "⇧⌘Z", windows: "Ctrl+Y", linux: "Ctrl+Shift+Z" };
    expect(shortcutLabel("redo", platform)).toBe(redo[platform]);
    expect(shortcutLabel("multiSelect", platform)).toBe(platform === "mac" ? "⌘" : "Ctrl");
    expect(shortcutLabel("brushResize", platform)).toBe(platform === "mac" ? "⌃" : "Ctrl");
  });
});

afterEach(() => { document.body.replaceChildren(); useAppStore.setState(useAppStore.getInitialState()); });

it("reserves editing, composition, menus, modal and busy contexts", () => {
  const action = vi.fn();
  const stop = listenViewportKeydown(action);
  try {
    const input = document.body.appendChild(document.createElement("input"));
    input.dispatchEvent(key("s", { ctrlKey: true }));
    window.dispatchEvent(key("b", { isComposing: true }));
    window.dispatchEvent(key("b", { repeat: true }));
    for (const role of ["dialog", "menu"]) {
      const overlay = document.body.appendChild(document.createElement("div"));
      overlay.setAttribute("role", role);
      window.dispatchEvent(key("b"));
      overlay.remove();
    }
    useAppStore.setState({ importBusy: true });
    window.dispatchEvent(key("b"));
    expect(action).not.toHaveBeenCalled();
    useAppStore.setState({ importBusy: false });
    window.dispatchEvent(key("b"));
    expect(action).toHaveBeenCalledOnce();
  } finally { stop(); }
});

it("keeps tool letters usable after adjusting a range or toggle and reserves native control keys", () => {
  const action = vi.fn();
  const stop = listenViewportKeydown(action);
  try {
    for (const type of ["range", "checkbox", "radio"]) {
      const control = document.body.appendChild(document.createElement("input"));
      control.type = type;
      control.dispatchEvent(key("s"));
      control.dispatchEvent(key("ArrowRight"));
      control.dispatchEvent(key(" "));
      control.dispatchEvent(key("Enter"));
    }
    expect(action.mock.calls.map(([event]) => event.key)).toEqual(["s", "s", "s"]);
  } finally { stop(); }
});
