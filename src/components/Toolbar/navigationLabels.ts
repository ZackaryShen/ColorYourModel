import type { Lang } from "../../i18n";

const labels = {
  rail: { zh: "工具栏", en: "Tools" },
  view: { zh: "查看", en: "View tools" },
  regions: { zh: "分区工具", en: "Region tools" },
  paint: { zh: "涂色工具", en: "Paint tools" },
  surface: { zh: "表面定制", en: "Surface" },
  reset: { zh: "重置分区", en: "Reset regions" },
  undo: { zh: "撤销", en: "Undo" },
  redo: { zh: "重做", en: "Redo" },
  noUndo: { zh: "当前盘没有可撤销的操作。", en: "No edits to undo on this plate." },
  undoLasso: { zh: "撤销套索的最后一个选点。", en: "Remove the last lasso point." },
  redoLasso: { zh: "请先闭合或取消套索，再重做。", en: "Close or cancel the lasso before redoing an edit." },
  noRedo: { zh: "当前盘没有可重做的操作。", en: "No edits to redo on this plate." },
  export: { zh: "导出", en: "Export" },
} as const;

export function navigationLabel(key: keyof typeof labels, language: Lang) {
  return labels[key][language];
}
