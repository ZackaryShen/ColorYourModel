import { useId, useLayoutEffect, useRef } from "react";
import { useT } from "../i18n";
import { useAppStore } from "../store/appStore";
import { shortcutLabel, shortcutPlatform, toolShortcutKeys } from "../utils/shortcuts";
import "./shortcutReference.css";

type Entry = [label: string, keys: string];

export function ShortcutReference({ onClose }: { onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const title = useId();
  const t = useT();
  const zh = useAppStore(s => s.language === "zh");
  const platform = shortcutPlatform();
  const mac = platform === "mac";
  useLayoutEffect(() => {
    const dialog = ref.current!;
    if (!dialog.open) dialog.showModal();
  }, []);

  const commands: Entry[] = [
    [t("menu.import"), shortcutLabel("import")], [t("menu.save"), shortcutLabel("save")],
    [t("menu.saveAs"), shortcutLabel("saveAs")], [t("menu.export"), shortcutLabel("export")],
    [zh ? "撤销" : "Undo", shortcutLabel("undo")], [zh ? "重做" : "Redo", shortcutLabel("redo")],
    [t("menu.debugLog"), shortcutLabel("debugLog")],
  ];
  const tools: Entry[] = Object.entries(toolShortcutKeys).map(([tool, key]) => [t("toolName." + tool), key]);
  const model: Entry[] = [
    [zh ? "增减选中分区" : "Add or remove a region", shortcutLabel("multiSelect") + (zh ? " + 点击" : " + Click")],
    [zh ? "显示或隐藏所选分区" : "Show or hide selection", "H"],
    [zh ? "调整笔刷半径" : "Resize brush", shortcutLabel("brushResize") + (zh ? " + 滚轮" : " + Wheel")],
    [zh ? "临时旋转模型" : "Orbit while using a tool", (mac ? "Option" : "Alt") + (zh ? " + 拖动" : " + Drag")],
  ];
  const editing: Entry[] = [
    [zh ? "闭合套索" : "Close lasso", "Enter"],
    [zh ? "退回一个套索点" : "Remove last lasso point", mac ? "Delete ⌫" : "Backspace"],
    [zh ? "取消套索" : "Cancel lasso", "Esc"],
    [zh ? "清除种子点" : "Clear seed points", mac ? "Delete ⌫" : "Backspace"],
    [zh ? "盘标签间切换" : "Move between focused plate tabs", "←  →"],
  ];

  function section(name: string, entries: Entry[]) {
    return <section><h3>{name}</h3><dl>{entries.map(([label, keys]) =>
      <div key={label}><dt>{label}</dt><dd><kbd>{keys}</kbd></dd></div>
    )}</dl></section>;
  }

  return <dialog ref={ref} aria-modal="true" aria-labelledby={title} className="shortcut-reference"
    onCancel={event => { event.preventDefault(); onClose(); }}
    onClick={event => { if (event.target === event.currentTarget) {
      const r = event.currentTarget.getBoundingClientRect();
      if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) onClose();
    } }}>
    <div className="shortcut-reference__header">
      <h2 id={title}>{zh ? "键盘快捷键" : "Keyboard shortcuts"}</h2>
      <span>{({ mac: "macOS", windows: "Windows", linux: "Linux" })[platform]}</span>
      <button type="button" onClick={onClose} aria-label={zh ? "关闭" : "Close"} autoFocus>
        <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" aria-hidden="true"><path d="m4 4 8 8m0-8-8 8"/></svg>
      </button>
    </div>
    <div className="shortcut-reference__body">
      {section(zh ? "文件与历史" : "File and history", commands)}
      {section(zh ? "工具" : "Tools", tools)}
      {section(zh ? "模型与分区" : "Model and regions", model)}
      {section(zh ? "编辑与导航" : "Editing and navigation", editing)}
    </div>
  </dialog>;
}
