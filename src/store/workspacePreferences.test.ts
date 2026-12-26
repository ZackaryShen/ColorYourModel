import { afterEach, expect, it } from "vitest";
import { useAppStore } from "./appStore";
import { PaintTool } from "../types/mesh";

it("retains studio preferences, ordered favorites and five distinct recent paths", async () => {
  const s = useAppStore.getState();
  s.setStudioMinimal(true);
  s.setRenderQuality("high");
  s.setCompactTools(true);
  s.setPinnedTools([PaintTool.Fill, PaintTool.SmartBrush]);
  for (const path of ["a", "b", "c", "d", "e", "f", "d"]) s.rememberFile(path);
  const saved = localStorage.getItem("cym-prefs")!;
  useAppStore.setState(useAppStore.getInitialState());
  localStorage.setItem("cym-prefs", saved);
  await useAppStore.persist.rehydrate();
  expect(useAppStore.getState()).toMatchObject({ studioMinimal: true, renderQuality: "high", compactTools: true,
    pinnedTools: [PaintTool.Fill, PaintTool.SmartBrush], recentFiles: ["d", "f", "e", "c", "b"] });
});

afterEach(() => {
  useAppStore.setState(useAppStore.getInitialState());
  localStorage.removeItem("cym-prefs");
});

it("restores motion, docking and guidance choices without duplicating completed tips", async () => {
  const s = useAppStore.getState();
  s.setMotionLevel("off");
  s.setPaletteCollapsed(true);
  s.setGuideEnabled(false);
  s.setTooltipsEnabled(false);
  s.markGuideSeen("intro");
  s.markGuideSeen("intro");
  const saved = localStorage.getItem("cym-prefs")!;
  useAppStore.setState(useAppStore.getInitialState());
  localStorage.setItem("cym-prefs", saved);
  await useAppStore.persist.rehydrate();
  expect(useAppStore.getState()).toMatchObject({
    motionLevel: "off", paletteCollapsed: true, guideEnabled: false, tooltipsEnabled: false, guideSeen: ["intro"],
  });
});

it("preserves valid legacy preferences and ignores invalid workspace settings", async () => {
  localStorage.setItem("cym-prefs", JSON.stringify({ version: 1, state: {
    language: "en", motionLevel: "fast", paletteCollapsed: "false", guideEnabled: 3, guideSeen: ["intro", 1, "intro"],
  } }));
  await useAppStore.persist.rehydrate();
  expect(useAppStore.getState()).toMatchObject({ language: "en", motionLevel: "full", paletteCollapsed: false, guideEnabled: true, guideSeen: ["intro"] });
});
