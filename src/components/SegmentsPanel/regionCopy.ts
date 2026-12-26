import { useAppStore } from "../../store/appStore";

const labels = {
  zh: {
    diagnostics: "视口诊断", selected: "所选分区", rename: "重命名", isolate: "仅显示此区", groupVisibility: "显隐所选区",
    faces: "面", target: "目标数量", angle: "折角阈值", scale: "分区尺度",
    generate: "生成模型分区", generateHint: "分区后可逐区填色", fuse: "一键分区",
    surface: "表面色", region: "分区色", display: "显示设置", reset: "复位视角",
    flat: "平整", lit: "光影", import: "导入模型", emptyHint: "将模型拖到这里",
  },
  en: {
    diagnostics: "Diagnostics", selected: "Selected region", rename: "Rename", isolate: "Isolate region", groupVisibility: "Toggle selected regions",
    faces: "faces", target: "Target count", angle: "Crease angle", scale: "Region scale",
    generate: "Generate regions", generateHint: "Partition the model to fill one region at a time.", fuse: "Partition model",
    surface: "Surface", region: "Regions", display: "Display settings", reset: "Reset view",
    flat: "Flat", lit: "Lit", import: "Import model", emptyHint: "Drop a model here",
  },
};

export function useRegionCopy() {
  return labels[useAppStore(s => s.language)];
}
