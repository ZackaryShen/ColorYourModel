import { PaintTool } from "../types/mesh";

export type ShortcutPlatform = "mac" | "windows" | "linux";
export type CommandShortcut = "import" | "save" | "saveAs" | "export" | "undo" | "redo" | "debugLog";
type Shortcut = CommandShortcut | "multiSelect" | "brushResize";

export function shortcutPlatform(): ShortcutPlatform {
  const platform = typeof navigator === "undefined" ? "" : navigator.platform;
  if (/mac/i.test(platform)) return "mac";
  return /win/i.test(platform) ? "windows" : "linux";
}

const commands: Record<CommandShortcut, readonly [string, boolean]> = {
  import: ["O", false], save: ["S", false], saveAs: ["S", true], export: ["E", true],
  undo: ["Z", false], redo: ["Z", true], debugLog: ["L", true],
};

export function shortcutLabel(id: Shortcut, platform = shortcutPlatform()): string {
  const mac = platform === "mac";
  if (id === "multiSelect") return mac ? "⌘" : "Ctrl";
  if (id === "brushResize") return mac ? "⌃" : "Ctrl";
  if (id === "redo" && platform === "windows") return "Ctrl+Y";
  const [key, shift] = commands[id];
  if (mac) return (shift ? "⇧⌘" : "⌘") + key;
  return (shift ? "Ctrl+Shift+" : "Ctrl+") + key;
}

export function commandForKey(event: KeyboardEvent, platform = shortcutPlatform()): CommandShortcut | undefined {
  if (event.altKey || event.ctrlKey === event.metaKey) return;
  const key = event.key.toUpperCase();
  const nativeMod = platform === "mac" ? event.metaKey : event.ctrlKey;
  // Save, history and the diagnostic panel historically also accepted Control on Mac.
  if (key === "Y" && !event.shiftKey) return "redo";
  for (const [id, [letter, shift]] of Object.entries(commands)) {
    if (letter !== key || shift !== event.shiftKey) continue;
    if (nativeMod || ["save", "saveAs", "undo", "redo"].includes(id) || (id === "debugLog" && event.ctrlKey)) return id as CommandShortcut;
  }
}

export const toolShortcutKeys: Partial<Record<PaintTool, string>> = {
  [PaintTool.View]: "V", [PaintTool.Brush]: "B", [PaintTool.SmartBrush]: "S", [PaintTool.Fill]: "G",
  [PaintTool.Eyedropper]: "I", [PaintTool.Eraser]: "E", [PaintTool.Lasso]: "L",
};
