import type { Lang } from "../../i18n";
import type { WorkspaceIconName } from "../WorkspaceIcon";

export type GuideStep = "partition" | "smart" | "fill" | "projection";
export const steps: readonly GuideStep[] = ["partition", "smart", "fill", "projection"];
export const icons: Record<GuideStep, WorkspaceIconName> = {
  partition: "regions", smart: "smart", fill: "fill", projection: "projection",
};

type StepCopy = { label: string; title: string; text: string };
type Copy = {
  tour: string; tip: string; skip: string; next: string; done: string; dismiss: string; disable: string;
  locate: string; refine: string; paint: string;
  imported: StepCopy; ready: StepCopy;
  steps: Record<GuideStep, StepCopy>;
  tips: Record<GuideStep, string>;
};
export const guideCopy: Record<Lang, Copy> = {
  zh: {
    tour: "工作台导览", tip: "工作台提示", skip: "跳过", next: "下一步", done: "知道了",
    dismiss: "关闭提示", disable: "不再提示",
    locate: "定位图片投影", refine: "智能笔细调", paint: "直接上色",
    imported: { label: "分区", title: "为白模划分区域", text: "点画布下方的「一键分区」，再到右侧检查分区边界。" },
    ready: { label: "分区", title: "分区已就绪", text: "用智能笔在分区内细画，或用填充一次涂满整个分区。" },
    steps: {
      partition: { label: "分区", title: "先分区，再沿边界上色", text: "导入白模后，点画布里的「一键分区」。右侧列表可以检查、拆分或合并分区。" },
      smart: { label: "智能笔", title: "用智能笔沿边界画", text: "在下方色板选色，用「智能笔」从分区内起笔拖动。笔触会留在起笔的分区里。" },
      fill: { label: "点涂", title: "点涂整个分区", text: "选「填充」，将鼠标移到模型上。确认高亮范围后单击，再换色点下一个分区。" },
      projection: { label: "贴图", title: "用图片映射添加图案", text: "从「表面定制」打开「图片投影」，预览后应用。完成涂色后，点顶栏「导出」选择输出格式。" },
    },
    tips: {
      partition: "准备沿边界上色？白模可从画布的「一键分区」开始，也可以用左侧「分区画笔」手动划区。",
      smart: "模型已有分区。选「智能笔」从一个区内起笔，笔触会沿着这一区的边界收住。",
      fill: "用「填充」点涂时，先看鼠标下的高亮区域。单击上色，再换一个色样继续。",
      projection: "要打印带图案的模型，可在顶栏「导出」里打开 3MF 选项，检查模型颜色与耗材槽。",
    },
  },
  en: {
    tour: "Workspace tour", tip: "Workspace tip", skip: "Skip", next: "Next", done: "Got it",
    dismiss: "Dismiss tip", disable: "Turn off tips",
    locate: "Show tool", refine: "Refine with Smart", paint: "Use Fill",
    imported: { label: "Regions", title: "Define the regions", text: "Choose Partition model below the canvas, then inspect the regions on the right." },
    ready: { label: "Regions", title: "Regions are ready", text: "Brush details inside a boundary or fill a whole region in one click." },
    steps: {
      partition: { label: "Regions", title: "Give the paint a boundary", text: "Import a blank mesh and choose Partition model on the canvas. Inspect, split or merge its regions in the right panel." },
      smart: { label: "Smart", title: "Brush inside a region", text: "Choose a swatch below the canvas. Select Smart and drag from inside a region to keep the stroke within its boundary." },
      fill: { label: "Fill", title: "Colour a region with one click", text: "Select Fill and hover over the model. Click the highlighted region, then pick another swatch for the next region." },
      projection: { label: "Project", title: "Project an image onto the surface", text: "Open Image projection under Surface, preview the design and apply it. When the paint is ready, choose Export in the header." },
    },
    tips: {
      partition: "To paint within boundaries, choose Partition model on a blank mesh. Use Segment Brush under Region tools to define a region by hand.",
      smart: "This plate has regions. With Smart, start a stroke inside one region to keep the paint within its boundary.",
      fill: "With Fill, hover to preview the region. Click to colour it, then choose another swatch for the next region.",
      projection: "To print your surface design, open the 3MF options under Export and check the model colours against the filament slots.",
    },
  },
};
