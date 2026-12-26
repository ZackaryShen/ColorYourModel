import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SeedPanel } from "./SeedPanel";
import { DialogShell } from "./DialogShell";
import { useState } from "react";
import { useAppStore } from "../store/appStore";
import { DEFAULT_EXPERIMENTAL_FEATURES } from "../experimentalFeatures";
import type { SeedPoint } from "../types/mesh";
import { registerHistoryScheduler } from "../hooks/useHistory";
import { registerEditDrain } from "../utils/pendingEdits";
import { createSerialPaintQueue } from "./Viewport/paintQueue";

// ── Tauri `invoke` mock with call capture ──────────────────────────
// `vi.hoisted` lets the vi.mock factory reference the same mock instance.
const { mockInvoke, calls } = vi.hoisted(() => {
  const calls: { cmd: string; args: unknown }[] = [];
  const mockInvoke = vi.fn(async (cmd: string, args: unknown) => {
    calls.push({ cmd, args });
    if (cmd === "recommend_seeds") {
      // 3 advisory seeds, same shape the backend returns.
      return [
        { point: [1, 2, 3], faceIndex: 10 },
        { point: [4, 5, 6], faceIndex: 20 },
        { point: [7, 8, 9], faceIndex: 30 },
      ];
    }
    if (cmd === "seed_grow" || cmd === "fuse_segmentation") {
      return {
        segments: [{ label: 0, name: "r0", color: "#ffffff" }],
        segmentLabels: [0, 0, 1],
        faceColors: [],
      };
    }
    if (cmd === "reset_segmentation") {
      return { segments: [], segmentLabels: [], faceColors: [] };
    }
    return {};
  });
  return { mockInvoke, calls };
});

vi.mock("@tauri-apps/api/core", () => ({ invoke: mockInvoke }));

const resetStore = () => {
  useAppStore.setState({
    activeTool: "seed",
    seedPoints: [],
    suggestedSeeds: [],
    statusMessage: "",
    // Pin UI language: the app default now follows the OS locale, but these
    // tests assert Chinese strings regardless of the environment locale.
    language: "zh",
    // The onGrow/onResetAll regressions exercise the manual-grow flow; the
    // store defaults to segmentMode:"auto" (one-click fuse), which renders
    // neither the 推荐 seeds nor the 生长 button. Pin manual mode explicitly.
    segmentMode: "manual",
  } as Partial<ReturnType<typeof useAppStore.getState>>);
};

beforeEach(() => {
  calls.length = 0;
  resetStore();
});

const suggestBtn = () => screen.getByRole("button", { name: /推荐种子/ });
// Exact name: the segment-mode tab「手动（生长）」also contains 生长, so a
// bare /生长/ regex matches two buttons and throws getMultipleElementsFound.
const growBtn = () => screen.getByRole("button", { name: "生长" });

it.each(["fuse_segmentation", "seed_grow"])("finishes %s before a later reset even when a brush is pending", async (cmd) => {
  const queue = createSerialPaintQueue<() => Promise<void>>((job) => job());
  const unload = registerEditDrain(queue.whenIdle);
  const detach = registerHistoryScheduler(queue.enqueueAction);
  let release!: () => void;
  queue.enqueue(() => new Promise<void>((done) => { release = done; }));
  try {
    useAppStore.setState({
      segmentMode: cmd === "seed_grow" ? "manual" : "auto",
      seedPoints: [{ x: 1, y: 2, z: 3, faceIndex: 10 }],
    });
    render(<SeedPanel />);
    fireEvent.click(cmd === "seed_grow" ? growBtn() : screen.getByRole("button", { name: "融合生成" }));
    fireEvent.click(screen.getByRole("button", { name: /清空分区/ }));
    fireEvent.click(screen.getByRole("button", { name: "确认清空" }));
    const order = () => calls.map((c) => c.cmd).filter((name) => name === cmd || name === "reset_segmentation");
    expect(order()).toEqual([]);
    await act(async () => {
      release();
      await queue.whenIdle();
    });
    expect(order()).toEqual([cmd, "reset_segmentation"]);
    expect(useAppStore.getState().seedPoints).toEqual([]);
  } finally {
    release();
    unload();
    detach();
  }
});

describe("SeedPanel.onGrow — iter60/61/63 回归（建议种子 → 生成 一步到位）", () => {
  it("只有 suggestedSeeds（无 accepted seedPoints）也能生长", async () => {
    const user = userEvent.setup();
    render(<SeedPanel />);

    // 点「建议种子」→ 拿到 3 个建议
    await user.click(suggestBtn());
    await waitFor(() =>
      expect(useAppStore.getState().suggestedSeeds.length).toBe(3)
    );
    expect(calls.some((c) => c.cmd === "recommend_seeds")).toBe(true);

    // 直接点「生成」—— 这是用户之前卡住的操作
    await user.click(growBtn());
    await waitFor(() =>
      expect(calls.some((c) => c.cmd === "seed_grow")).toBe(true)
    );

    expect(useAppStore.getState().canUndo).toBe(true);
    const grow = calls.find((c) => c.cmd === "seed_grow")!;
    const payload = (grow.args as { seeds: { point: number[]; face_index: number }[] })
      .seeds;
    // 回归断言：必须拿 3 个建议种子去生长（旧代码会静默 return）
    expect(payload).toHaveLength(3);
    expect(payload[0]).toEqual({ point: [1, 2, 3], face_index: 10 });
    // iter61：生长后保留建议幽灵标记作为微调参考，不清空
    expect(useAppStore.getState().suggestedSeeds.length).toBe(3);
  });

  it("手动种子与建议种子共同参与生长（并集）", async () => {
    const user = userEvent.setup();
    const accepted: SeedPoint[] = [
      { x: 0, y: 0, z: 0, faceIndex: 1 },
      { x: 1, y: 1, z: 1, faceIndex: 2 },
    ];
    useAppStore.setState({
      seedPoints: accepted,
      suggestedSeeds: [{ x: 9, y: 9, z: 9, faceIndex: 99 }],
    });
    render(<SeedPanel />);

    await user.click(growBtn());
    await waitFor(() =>
      expect(calls.some((c) => c.cmd === "seed_grow")).toBe(true)
    );
    const grow = calls.find((c) => c.cmd === "seed_grow")!;
    const payload = (grow.args as { seeds: { point: number[]; face_index: number }[] })
      .seeds;
    // iter63：并集 = 2 手动 + 1 建议 = 3，而非只取手动种子
    expect(payload).toHaveLength(3);
    expect(payload[0]).toEqual({ point: [0, 0, 0], face_index: 1 });
    expect(payload[2]).toEqual({ point: [9, 9, 9], face_index: 99 });
  });

  it("什么种子都没有 → 不调 seed_grow，给出提示", async () => {
    const user = userEvent.setup();
    render(<SeedPanel />);

    await user.click(growBtn());
    // 让微任务跑完
    await new Promise((r) => setTimeout(r, 30));
    expect(calls.some((c) => c.cmd === "seed_grow")).toBe(false);
    expect(useAppStore.getState().statusMessage).toContain("请至少放置一个种子");
  });
});

describe("SeedPanel.onResetAll — issue #28 in-app confirm", () => {
  // The old guard was `if (!window.confirm(...)) return;` — in the real
  // WebView2 that resolves async via tauri-plugin-dialog (#28), so the
  // truthy Promise bypassed the guard and the reset ran unasked. These
  // tests deliberately do NOT mock window.confirm: the flow must go
  // through the in-app ResetConfirmDialog (see utils/resetGate for the
  // phase contract).
  it("点「清空分区」 → 先弹应用内确认框，确认后才调 reset_segmentation + 清 transient", async () => {
    const user = userEvent.setup();
    // 预先塞入「旧的 × 按钮清不掉」的状态
    useAppStore.setState({
      seedPoints: [{ x: 1, y: 1, z: 1, faceIndex: 10 }],
      suggestedSeeds: [{ x: 2, y: 2, z: 2, faceIndex: 20 }],
      planarRegions: [{ plane: [0, 0, 0, 0], faceCount: 1, seed: { x: 0, y: 0, z: 0, faceIndex: 0 }, boundaryEdges: [], faceIndices: [] }],
      multiviewRegions: [],
      crossSectionRegions: [],
      seedEraseMode: true,
    });

    render(<SeedPanel />);
    await user.click(screen.getByRole("button", { name: /清空分区/ }));

    // #28 regression: the click itself must NOT wipe anything — the dialog
    // gates the destructive call.
    expect(calls.some((c) => c.cmd === "reset_segmentation")).toBe(false);
    expect(screen.getByText("清空所有分区")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "确认清空" }));
    await waitFor(() =>
      expect(calls.some((c) => c.cmd === "reset_segmentation")).toBe(true)
    );
    expect(calls.filter((c) => c.cmd === "reset_segmentation")).toHaveLength(1);

    // 前端 transient 数据全部清掉:BoundaryLines / 种子 / 擦除模式 都不会残留
    await waitFor(() => {
      const s = useAppStore.getState();
      expect(s.seedPoints).toHaveLength(0);
      expect(s.suggestedSeeds).toHaveLength(0);
      expect(s.planarRegions).toHaveLength(0);
      expect(s.seedEraseMode).toBe(false);
      expect(s.statusMessage).toContain("已清空分区");
    });
    // Dialog closed once the reset settled.
    await waitFor(() =>
      expect(screen.queryByText("清空所有分区")).toBeNull()
    );
  });

  it("取消确认 → 不发任何命令，对话框关闭", async () => {
    const user = userEvent.setup();

    render(<SeedPanel />);
    await user.click(screen.getByRole("button", { name: /清空分区/ }));
    expect(screen.getByText("清空所有分区")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "取消" }));
    await new Promise((r) => setTimeout(r, 30));

    expect(calls.some((c) => c.cmd === "reset_segmentation")).toBe(false);
    expect(screen.queryByText("清空所有分区")).toBeNull();
  });

  it("确认后运行中连点危险按钮 → reset_segmentation 只发一次（防双击）", async () => {
    const user = userEvent.setup();
    // Hold the reset in flight so the running phase is observable: the
    // default mock resolves instantly, which would close the dialog before
    // the assertion runs. Restore the default impl even on failure — a
    // leaked never-resolving reset would hang every later test in this file.
    let release!: () => void;
    const gate = new Promise<void>((r) => {
      release = r;
    });
    const prevImpl = mockInvoke.getMockImplementation();
    mockInvoke.mockImplementation(async (cmd: string, args: unknown) => {
      calls.push({ cmd, args });
      if (cmd === "reset_segmentation") {
        await gate;
        return { segments: [], segmentLabels: [], faceColors: [] };
      }
      return {};
    });

    try {
      render(<SeedPanel />);
      await user.click(screen.getByRole("button", { name: /清空分区/ }));
      await user.click(screen.getByRole("button", { name: "确认清空" }));

      // Mid-flight the confirm button is the disabled 清空中… state; a click
      // on a disabled button must not queue a second reset IPC.
      const runningBtn = screen.getByRole("button", { name: "清空中…" }) as HTMLButtonElement;
      expect(runningBtn.disabled).toBe(true);
      await user.click(runningBtn);
      expect(calls.filter((c) => c.cmd === "reset_segmentation")).toHaveLength(1);

      release();
      await waitFor(() =>
        expect(screen.queryByText("清空所有分区")).toBeNull()
      );
    } finally {
      release();
      mockInvoke.mockImplementation(prevImpl);
    }
  });
});

// ── Iteration 66: 「我没办法退出这个界面」修复 ─────────────────────
// SeedPanel 之前没有 × / Esc 关闭出口,用户反馈「无法退出」。
// 标题行右上角 × + Esc 都必须切回 View 工具(种子数据保留)。
describe("SeedPanel.onClose — iteration 66「无法退出」修复", () => {
  it("点标题行 × → activeTool 切回 View(种子/算法数据保留)", async () => {
    const user = userEvent.setup();
    useAppStore.setState({
      activeTool: "seed",
      seedPoints: [{ x: 1, y: 1, z: 1, faceIndex: 10 }],
      suggestedSeeds: [{ x: 2, y: 2, z: 2, faceIndex: 20 }],
    });

    render(<SeedPanel />);
    const closeBtn = screen.getByRole("button", { name: /关闭种子面板/ });
    await user.click(closeBtn);

    // activeTool 切走 → SeedPanel 会被条件渲染自动卸载
    expect(useAppStore.getState().activeTool).toBe("view");
    // 重要:已放置的种子应该保留,避免「关掉再回来还要重新布置」的体验断裂
    expect(useAppStore.getState().seedPoints).toHaveLength(1);
    expect(useAppStore.getState().suggestedSeeds).toHaveLength(1);
    // 不应该触发任何 Tauri 命令,纯前端本地切换
    expect(calls).toHaveLength(0);
  });

  it("Esc → activeTool 切回 View", async () => {
    useAppStore.setState({ activeTool: "seed" });
    render(<SeedPanel />);

    // 派发原生 keydown,模拟键盘 Esc
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await new Promise((r) => setTimeout(r, 10));
    expect(useAppStore.getState().activeTool).toBe("view");
  });
});

describe("SeedPanel 折角滑杆 — 下限与默认值回归（godzilla fuse 探针）", () => {
  // 0° 下限是刻死的：后端 fuse 在 2° 才能把光滑雕塑体（哥斯拉 86.7% 巨区 →
  // 13%）分出头/四肢/尾巴，见 segment::godzilla_soft_fold_feasibility /
  // fuse_floor_e2e。滑杆若退回 min=5，雕塑类模型会重新退化成一个巨区。
  // 默认值 2026-10-04 起为 5°（先生产品决策，原 2°）：硬表面模型 5° 首切
  // 更合理；雕塑类用户按滑杆提示手动调回 2-3°——下限 0° 保证了这条路畅通。
  it("折角滑杆 min=0（0° 已探针验证可终止）且默认值 5°", () => {
    // 前序失败用例的 /生长/ 选择器会误点「手动（生长）」模式 Tab 并把
    // segmentMode 泄漏为 manual；本用例只关心 auto 模式下的滑杆，显式归位。
    useAppStore.setState({ segmentMode: "auto" });
    const { container } = render(<SeedPanel />);
    const ranges = Array.from(
      container.querySelectorAll('input[type="range"]')
    ) as HTMLInputElement[];
    const fold = ranges.find((r) => r.min === "0");
    expect(fold).toBeTruthy();
    expect(fold!.max).toBe("35");
    expect(fold!.value).toBe("5");
  });
});

describe("SeedPanel experimental gates (Preferences)", () => {
  const setFeatures = (on: Record<string, boolean>) =>
    useAppStore.setState({
      experimentalFeatures: {
        ...DEFAULT_EXPERIMENTAL_FEATURES,
        ...on,
      },
    } as Partial<ReturnType<typeof useAppStore.getState>>);

  it("default (all gates off) hides detectors and weight sliders, keeps 推荐/生长", () => {
    render(<SeedPanel />);
    expect(screen.queryByRole("button", { name: "平面种子" })).toBeNull();
    expect(screen.queryByRole("button", { name: "多视角" })).toBeNull();
    expect(screen.queryByRole("button", { name: "截面" })).toBeNull();
    expect(screen.queryByRole("button", { name: "自动识别眼睛" })).toBeNull();
    expect(screen.queryByRole("button", { name: "眼睛识别" })).toBeNull();
    expect(screen.queryByRole("button", { name: /点选分区/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "全部显示" })).toBeNull();
    expect(screen.queryByText("显著性·曲率")).toBeNull();
    expect(screen.queryByText("显著性·凹度")).toBeNull();
    expect(suggestBtn()).toBeTruthy();
    expect(growBtn()).toBeTruthy();
    // The eraser toggle is a KEPT feature, relabelled per user feedback.
    expect(screen.getByRole("button", { name: "启用种子擦除" })).toBeTruthy();
  });

  it("opting in renders the detector rows and the weight sliders", () => {
    setFeatures({
      seedDetectPlanar: true,
      seedDetectMultiview: true,
      seedDetectCrossSection: true,
      seedWeightSliders: true,
      seedEyeDetect: true,
    });
    render(<SeedPanel />);
    expect(screen.getByRole("button", { name: "平面种子" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "多视角" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "截面" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "自动识别眼睛" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "眼睛识别" })).toBeTruthy();
    expect(screen.getByRole("button", { name: /点选分区/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "全部显示" })).toBeTruthy();
    expect(screen.getByText("显著性·曲率")).toBeTruthy();
    expect(screen.getByText("显著性·凹度")).toBeTruthy();
  });

  it("offers solo and restore when just the planar detector is enabled", () => {
    setFeatures({ seedDetectPlanar: true });
    render(<SeedPanel />);
    expect(screen.getByTitle("只显 Layer 1 平面")).toBeTruthy();
    expect(screen.getByRole("button", { name: "全部显示" })).toBeTruthy();
  });

  it("hidden weight sliders degrade recommend_seeds to default weights (no leak)", async () => {
    // Drag the curvature slider to a non-default value while the feature is
    // on, then hide the feature: the next recommend must go out with the
    // in-code defaults, never the pre-hide 1.8.
    setFeatures({ seedWeightSliders: true });
    render(<SeedPanel />);
    const ranges = screen.getAllByRole("slider") as HTMLInputElement[];
    const weightSliders = ranges.filter(
      (r) => r.min === "0" && r.max === "2",
    );
    expect(weightSliders).toHaveLength(2); // curv + conc
    fireEvent.change(weightSliders[0]!, { target: { value: "1.8" } });

    setFeatures({ seedWeightSliders: false });
    const user = userEvent.setup();
    await user.click(suggestBtn());
    await waitFor(() =>
      expect(calls.some((c) => c.cmd === "recommend_seeds")).toBe(true),
    );
    const rec = calls.find((c) => c.cmd === "recommend_seeds")!;
    expect(rec.args).toEqual({ count: 12, curvature: 1, concavity: 1 });
  });
});

it('cancelling another modal preserves the seed tool and placed seeds', () => {
  const seeds = [{x:1,y:2,z:3,faceIndex:0}];
  useAppStore.setState({activeTool:'seed', seedPoints:seeds});
  function Scene() {
    const [open,setOpen] = useState(true);
    return <><SeedPanel/>{open && <DialogShell title="Exit?" body="Discard?" icon="!" onCancel={() => setOpen(false)}><button>Cancel</button></DialogShell>}</>;
  }
  render(<Scene/>);
  fireEvent.keyDown(window, {key:'Escape'});
  expect(screen.queryByRole('alertdialog')).toBeNull();
  expect(useAppStore.getState().activeTool).toBe('seed');
  expect(useAppStore.getState().seedPoints).toEqual(seeds);
});

it('ordinary Escape outside a modal still leaves the seed tool', () => {
  render(<SeedPanel/>);
  fireEvent.keyDown(window, {key:'Escape'});
  expect(useAppStore.getState().activeTool).toBe('view');
});
