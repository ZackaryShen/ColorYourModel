import { DEFAULT_GRADIENT_STOPS, MAX_GRADIENT_STOPS, MIN_GRADIENT_STOPS, type GradientColor } from "../utils/gradientPaint";
import { create, type StateCreator } from "zustand";
import { persist, createJSONStorage, type StateStorage } from "zustand/middleware";
import { MeshData, TabInfo, PaintTool, Segment, SeedPoint, PlanarRegion, MultiViewRegion, CrossSectionRegion, EyeRegion, type GradientPaintContext } from "../types/mesh";
import type { PersistedExportSelection } from "../types/export";
import { translate, type Lang } from "../i18nDict";
import { log } from "../utils/logger";
import {
  sanitizeAlgorithmParams,
  isAlgorithmKind,
  type AlgorithmParams,
  type AlgorithmKind,
} from "../types/segment";
import {
  DEFAULT_EXPERIMENTAL_FEATURES,
  sanitizeExperimentalFeatures,
  type ExperimentalFeatureId,
} from "../experimentalFeatures";

export type MotionLevel = "full" | "reduced" | "off";

interface WorkspacePreferences {
  motionLevel: MotionLevel;
  paletteCollapsed: boolean;
  studioMinimal: boolean;
  renderQuality: "economy" | "standard" | "high";
  compactTools: boolean;
  pinnedTools: PaintTool[];
  recentFiles: string[];
  guideEnabled: boolean;
  tooltipsEnabled: boolean;
  guideSeen: string[];
}

interface AppStore extends WorkspacePreferences {
  setMotionLevel: (level: MotionLevel) => void;
  setPaletteCollapsed: (collapsed: boolean) => void;
  setStudioMinimal: (value: boolean) => void;
  setRenderQuality: (value: WorkspacePreferences["renderQuality"]) => void;
  setCompactTools: (value: boolean) => void;
  setPinnedTools: (value: PaintTool[]) => void;
  rememberFile: (path: string) => void;
  forgetFile: (path: string) => void;
  setGuideEnabled: (enabled: boolean) => void;
  setTooltipsEnabled: (enabled: boolean) => void;
  markGuideSeen: (id: string) => void;
  // Mesh
  meshData: MeshData | null;
  tabs: TabInfo[];
  activeTabId: number | null;
  tabEpoch: number;
  tabViews: Record<number, number[]>;
  isLoaded: boolean;
  /** Path of the 3MF this model was opened from, or null when the model came
   *  from an STL (there is nothing to save back to). Set by the import hook
   *  and updated by Save As, so Cmd+S can write straight back into the file
   *  the user opened — a 3MF is both the export and the project. */
  projectPath: string | null;
  importSourcePath: string | null;
  /** Shared across picker, toolbar, menu and drag import hook instances. */
  importBusy: boolean;
  saveBusy: boolean;
  pendingImportPath: string | null;
  pendingCloseTabId: number | null;

  // Tool
  activeTool: PaintTool;
  brushRadius: number;
  brushStrength: number;
  brushFalloff: "linear" | "smooth" | "step";
  gradientEnabled: boolean;
  gradientStops: GradientColor[];
  gradientContext: GradientPaintContext | null;
  hasGradientPaint: boolean;
  showSavedGradientGuide: boolean;
  /** Material shading mode (iteration 18 hotfix + iteration 19). "flat" =
   *  meshBasicMaterial — exact per-face color, no lighting, ideal for final
   *  colour verification. "shaded" = meshLambertMaterial — Lambert diffuse,
   *  enough 3D shape readability without PBR complexity. */
  shadingMode: "flat" | "shaded";
  /** App theme (iteration 20; extended in 21). Drives `<html data-theme>` and
   *  therefore every CSS variable. Since iteration 21 the 3D canvas follows it
   *  too (`--bg-canvas`), together with the 3D overlay colours in Viewport. */
  theme: "dark" | "light";

  // Color
  currentColor: [number, number, number, number];

  // Segmentation
  segments: Segment[];
  selectedSegment: number | null;
  /** Segment currently under the cursor (paint view near-highlight / segment
   *  view hover-outline). Null when not hovering a segment. */
  hoveredSegment: number | null;
  /** Region preview from the inspector, independent of the pointer tool and Fill target. */
  inspectorHover: number | null;
  undoLassoPoint: (() => void) | null;
  clearLassoDraft: (() => void) | null;
  showViewportDiagnostics: boolean;
  /** Ordered merge multi-selection (issue #16), shared by SegmentsPanel rows
   *  and Viewport Ctrl+click. `mergePicked[0]` is the anchor: the region the
   *  others merge INTO, and the one `selectedSegment` tracks so the existing
   *  viewport highlight keeps meaning "the surviving region". Ordered, not a
   *  Set, because anchor identity is user intent — never inferable from label
   *  or size. Transient: NOT persisted (see partialize whitelist). */
  mergePicked: number[];
  snapEnabled: boolean;
  segmentView: boolean;

  // Transient toast (e.g. "添加分区成功"). Auto-cleared by the Toast component.
  toast: string | null;

  // History (backend-owned undo/redo). `canUndo`/`canRedo` drive the toolbar
  // buttons; `markHistoryDirty` is an optimistic hint after a paint stroke;
  // `resetHistory` clears both flags on model (re)load.
  canUndo: boolean;
  canRedo: boolean;

  // i18n
  language: Lang;

  // True when painting/segmentation changes exist that have not been exported
  // since the last export. Drives the exit confirmation (issue #7); never
  // persisted - a fresh session always starts clean.
  paintDirty: boolean;

  // Status
  statusMessage: string;
  /** DebugLogViewer panel visibility. Lives in the store so the StatusBar's
   *  🐞 button (same row as theme/language — the old floating corner button
   *  covered the language switch) can toggle the panel mounted in App.
   *  Transient: NOT persisted (see partialize whitelist). */
  debugLogOpen: boolean;
  setDebugLogOpen: (v: boolean) => void;
  /** Experimental-feature switches (developer mode), one boolean per id of
   *  EXPERIMENTAL_FEATURES (src/experimentalFeatures.ts). All default false:
   *  the default UI only exposes mature features. Persisted as ONE record via
   *  cym-prefs — registry, this field, initial state, partialize and merge
   *  must move together, because the custom merge silently drops unclaimed
   *  fields. */
  experimentalFeatures: Record<ExperimentalFeatureId, boolean>;
  setExperimentalFeature: (id: ExperimentalFeatureId, on: boolean) => void;
  /** History panel (issue #22): toggled from 视图 → 历史记录; docks as an
   *  extra column in the main layout. Transient: NOT persisted. */
  historyPanelOpen: boolean;
  setHistoryPanelOpen: (v: boolean) => void;
  /** Issue #23: RGB currently hovered in the used-colours swatches — the
   *  viewport highlights every face carrying it. Null = no preview.
   *  Transient: NOT persisted. */
  usedColourHover: [number, number, number] | null;
  setUsedColourHover: (rgb: [number, number, number] | null) => void;
  /** Issue #29 governance (acceptance round 4): live faces of the paint
   *  group under the cursor in the 绘制颜色 row — outlined in the viewport
   *  (blended variants included). Null = no preview. Transient. */
  paintSourceHoverFaces: number[] | null;
  setPaintSourceHoverFaces: (faces: number[] | null) => void;
  /** Paint results produced OUTSIDE the R3F tree (e.g. the colour
   *  find-&-replace section) park here; the Viewport applies them to the GPU
   *  geometry through the same incremental path in-canvas painting uses, then
   *  clears the slot. Transient: NOT persisted. */
  pendingPaintResult: { faces: number[]; colors: number[][] } | null;
  setPendingPaintResult: (r: { faces: number[]; colors: number[][] } | null) => void;
  /** Bumped whenever the timeline may have changed (any recorded op, an
   *  undo/redo/jump, a load). The history panel refetches on each bump. */
  historyVersion: number;
  isLoading: boolean;
  importProgress: number;
  importStage: string;
  /** Raw backend error string behind the import-failure modal (P0 2026-10-12:
   *  a broken/unsupported STL must surface as a dialog, not just a status-bar
   *  line). null = no dialog. Transient: NOT persisted. */
  importError: string | null;
  setImportError: (message: string | null) => void;

  // In-app debug HUD (visible paint/pick diagnostics — replaces the F12 console
  // which is unavailable in Tauri release builds, iteration 14).
  lastPaintDebug: string | null;
  // Live hover-state probe (iteration 30): updated on EVERY pointermove so the
  // user can watch hoveredSegment change in real time inside a release build.
  hoverProbe: string | null;

  // Last export dialog selection (persisted so re-exports don't re-pick).
  lastExportSelection: PersistedExportSelection | null;

  // Legacy persisted segmentation preference. Writers are all gone (the
  // IntelligentSegmentPanel was removed, then import-time auto-segmentation —
  // the fuse flow never consumed it); the fields stay so old localStorage
  // state still deserializes and Viewport's progress-bar stage plan keeps its
  // fallback. Do not new code depend on these.
  lastAlgorithmParams: AlgorithmParams | null;
  lastSegmentKind: AlgorithmKind | null;

  // Transient loading-status discriminator. The shared ProgressBar consults
  // this to decide whether to render the import UI or the segment UI. Both
  // listener events flip isLoading, but they want different stage plans —
  // the segment UI needs a canonical stage key + the active algorithm kind
  // to render "Stage X/Y: …", while the import UI just shows the raw loader
  // stage string.
  loadingKind: "import" | "segment";
  segmentProgress: number;
  segmentStage: string;
  // The algorithm kind the segmentation is currently running for. The import
  // auto-segment (Toolbar.handleImport) is the only live trigger since the
  // Intelligent Segmentation panel was retired (its role lives on in the
  // SeedPanel auto-fuse flow). NOTE: the setter currently has no callers --
  // pre-existing dead state, kept until the progress-bar stage plan is
  // revisited.
  segmentStageKind: AlgorithmKind | null;

  // Actions
  setMeshData: (data: MeshData, preserveProjectPath?: boolean) => void;
  setProjectPath: (path: string | null) => void;
  updateSegmentLabels: (labels: MeshData["segmentLabels"], segments: Segment[], faceColors?: MeshData["faceColors"]) => void;
  /** Write back the colors a paint command just produced into the CANONICAL
   *  `meshData.faceColors`. Mutates in place and deliberately does NOT call
   *  `set()`: the `meshData` object reference must stay identical so CameraFit /
   *  buildGeometry / paintColorArray never re-run (iteration 18, B3). Before
   *  this existed, paint only touched the GPU color attribute, so every undo
   *  snapshot was stale, redo restored nothing, and `finalizeSegment` recomputed
   *  from stale colors — wiping freshly painted faces (iteration 18, B2). */
  applyFaceColors: (updatedFaces: number[], updatedColors: number[][]) => void;
  setActiveTool: (tool: PaintTool) => void;
  setBrushRadius: (r: number) => void;
  setBrushStrength: (s: number) => void;
  setBrushFalloff: (f: "linear" | "smooth" | "step") => void;
  setGradientEnabled: (enabled: boolean) => void;
  setGradientStops: (stops: GradientColor[]) => void;
  rememberGradientContext: (context: GradientPaintContext) => void;
  syncProjectionOwnership: (hasProjectionPaint: boolean | undefined) => void;
  restoreHistoryGradient: (context: GradientPaintContext | null | undefined, hasGradientPaint: boolean | undefined) => void;
  setSavedGradientGuide: (show: boolean) => void;
  setShadingMode: (m: "flat" | "shaded") => void;
  setTheme: (t: "dark" | "light") => void;
  setCurrentColor: (c: [number, number, number, number]) => void;
  setSegments: (segments: Segment[]) => void;
  /** Replace segment *metadata* only, leaving `segmentLabels` untouched.
   *  Rename is the first operation that changes what a region is called
   *  without changing which faces belong to it, and `updateSegmentLabels`
   *  would force the caller to hand back a labels array it never received. */
  setSegmentMetadata: (segments: Segment[]) => void;
  setSelectedSegment: (id: number | null) => void;
  setHoveredSegment: (id: number | null) => void;
  /** Append/remove one label in the merge multi-select, preserving order and
   *  following `selectedSegment` to the (possibly new) anchor. */
  toggleMergePicked: (label: number) => void;
  /** Empty the merge multi-select. Deliberately does NOT touch
   *  `selectedSegment`: clearing a pending merge is not a deselect. */
  clearMergePicked: () => void;
  /** Bulk-replace the merge multi-select (prune effect / collapse-to-anchor). */
  setMergePicked: (list: number[]) => void;
  /** Issue #24: region labels currently hidden from display. View state
   *  ONLY — never touches labels, colours, the undo timeline, or exports.
   *  Cleared on model load; pruned when regions disappear. */
  hiddenSegments: Set<number>;
  setHiddenSegments: (s: Set<number>) => void;
  /** Issue #24: regions multi-picked via View-tool Ctrl+click — the H
   *  shortcut toggles visibility for the whole set. Outlined in the
   *  viewport; Esc / empty-space click / model load clears it. Transient:
   *  NOT persisted. */
  viewSelectedRegions: number[];
  setViewSelectedRegions: (v: number[]) => void;
  setSnapEnabled: (enabled: boolean) => void;
  setSegmentView: (enabled: boolean) => void;
  /** One-shot suggestion card (Viewport top-centre): raised right after the
   *  auto-fuse lands a partition while the user is NOT in segment view.
   *  Cleared by honoring it (segment view switched on) or by dismissing.
   *  Transient: NOT persisted (see partialize whitelist). */
  segmentViewHint: boolean;
  requestSegmentViewHint: () => void;
  dismissSegmentViewHint: () => void;
  /** GUI audit round 3 (B18): bumped by the View menu's "Reset view" item;
   *  CameraFit re-runs its fit on each tick, restoring the load framing. */
  viewResetTick: number;
  bumpViewReset: () => void;
  setToast: (msg: string | null) => void;
  // History flags + actions (frontend owns no timeline; see useHistory bridge).
  setHistoryFlags: (canUndo: boolean, canRedo: boolean) => void;
  markHistoryDirty: () => void;
  resetHistory: () => void;
  setStatusMessage: (msg: string) => void;

  // Seeded watershed tool (iteration 50): points the user clicks on the mesh.
  // Each seed grows into one region; the backend fills the rest by geometry.
  seedPoints: SeedPoint[];
  addSeedPoint: (p: SeedPoint) => void;
  clearSeedPoints: () => void;
  /** Iteration 51: eraser-mode toggle. While ON, clicking the mesh removes the
   *  seed nearest the click (within a tolerance radius) instead of adding a new
   *  one — so a misplaced seed can be fixed without clearing all of them.
   *  Transient on purpose: NOT persisted (see partialize whitelist). */
  seedEraseMode: boolean;
  removeSeedPoint: (index: number) => void;
  setSeedEraseMode: (v: boolean) => void;
  /** Pick-for-Eye sub-mode of the Seed tool. While ON, LEFT-click on the mesh
   *  sets `selectedSegment` to the hit face's partition label (and auto-exits
   *  pick mode) instead of placing a seed. Empty-space click clears selection.
   *  Replaces the previous "open SegmentsPanel and click a row" path for users
   *  who want to run eye-detect. Transient: NOT persisted (see partialize). */
  seedPickMode: boolean;
  setSeedPickMode: (v: boolean) => void;
  /** Iteration B (adversarial loop): the SeedPanel exposes two explicit
   *  partitioning techniques. `auto` = fuse (global edge-vote, one click, no
   *  seeds needed); `manual` = grow (geodesic watershed from seed points /
   *  suggested seeds). The two SHARE the eye-region reservation but are
   *  otherwise disjoint: planar/multiview/cross-section detectors feed the
   *  manual seed pool, the dihedral slider feeds fuse only. Default `auto`
   *  because fuse is the lower-friction path for a fresh model. Transient: NOT
   *  persisted (see partialize whitelist). */
  segmentMode: "auto" | "manual";
  setSegmentMode: (m: "auto" | "manual") => void;
  /** Iteration 52: advisory seed suggestions from the backend (weighted FPS over
   *  face centroids, biased to region interiors). Shown as ghost markers; the
   *  user accepts one by clicking it (moves to `seedPoints`) or ignores it. They
   *  never reach `seed_grow` until accepted, so a bad suggestion is harmless.
   *  Transient: NOT persisted. */
  suggestedSeeds: SeedPoint[];
  setSuggestedSeeds: (seeds: SeedPoint[]) => void;
  acceptSuggestedSeed: (index: number) => void;
  clearSuggestedSeeds: () => void;
  /** Layer 1 planar-region detection (`docs/09`): the flat patches the backend
   *  found, kept so the Viewport can outline each one with boundary lines. The
   *  region seeds are ALSO pushed into `suggestedSeeds` (ghost markers) so the
   *  user can accept them into `seed_grow` via the existing iter58-64 path.
   *  Transient: NOT persisted. */
  planarRegions: PlanarRegion[];
  setPlanarRegions: (regions: PlanarRegion[]) => void;
  clearPlanarRegions: () => void;
  /** 是否在 Viewport 中绘制 Layer 1 平面边界（默认 true）。切换只是显隐，数据保留。 */
  planarRegionsVisible: boolean;
  togglePlanarRegionsVisible: () => void;
  multiviewRegions: MultiViewRegion[];
  setMultiviewRegions: (regions: MultiViewRegion[]) => void;
  clearMultiviewRegions: () => void;
  multiviewRegionsVisible: boolean;
  toggleMultiviewRegionsVisible: () => void;
  crossSectionRegions: CrossSectionRegion[];
  setCrossSectionRegions: (regions: CrossSectionRegion[]) => void;
  clearCrossSectionRegions: () => void;
  crossSectionRegionsVisible: boolean;
  toggleCrossSectionRegionsVisible: () => void;
  /** Layer 5 (docs/10) eye-region semantic detection. The four sub-regions
   *  (globe / sclera / eyelid / socket) the backend found inside the user's eye
   *  ROI, kept so the Viewport can outline each semantic class with its own
   *  colour. Transient: NOT persisted. */
  eyeRegions: EyeRegion[];
  setEyeRegions: (regions: EyeRegion[]) => void;
  clearEyeRegions: () => void;
  eyeRegionsVisible: boolean;
  toggleEyeRegionsVisible: () => void;
  /** 只显当前层：传入要保留下来的层名，其余关闭。null 表示全开。 */
  setOnlyVisible: (which: "planar" | "multiview" | "crosssection" | "eye" | null) => void;
  setLoading: (loading: boolean) => void;
  setImportProgress: (progress: number, stage: string) => void;
  setLanguage: (lang: Lang) => void;
  markPaintExported: () => void;
  setLastPaintDebug: (s: string | null) => void;
  setHoverProbe: (s: string | null) => void;
  setLastExportSelection: (s: PersistedExportSelection | null) => void;
  setLastAlgorithmParams: (p: AlgorithmParams) => void;
  setLastSegmentKind: (k: AlgorithmKind) => void;
  setSegmentProgress: (progress: number, stage: string) => void;
  setSegmentStageKind: (kind: AlgorithmKind) => void;
  setLoadingKind: (kind: "import" | "segment") => void;
}

// ── Preference persistence (iteration 21) ─────────────────────────────────
// Iteration 20 only persisted `theme` through a hand-rolled localStorage pair.
// Every other preference (language, shading, brush params, current color) was
// reset on each launch. This block replaces that with zustand's `persist`
// middleware over an explicit whitelist.
//
// Design constraints established by the adversarial REFUTE pass:
//   - B1: do NOT use `migrate` for the legacy `cym-theme` key. `migrate` only
//     runs when the NEW key already exists, so on a first launch after upgrade
//     it never fires and the user's dark/light choice would be silently
//     overwritten by `prefers-color-scheme`. The legacy key is therefore read
//     in the *initializer* (see `theme:` below), which persist keeps whenever
//     no new payload exists.
//   - M3: brushStrength is clamped to [0.1, 1.0] to match the slider range in
//     BrushSettings (`min=0.1 max=1.0`); an out-of-range persisted value would
//     otherwise render a slider thumb that cannot be reproduced by dragging.
//   - M4: never let a disabled/partitioned localStorage short-circuit persist.
//     Falling back to an in-memory StateStorage keeps the whole rehydrate +
//     validation pipeline running, so behaviour is identical minus durability.
//   - M5: value-range validation lives in `merge`, NOT in `onRehydrateStorage`.
//     The latter runs synchronously *during* `create()`, when `useAppStore` is
//     still in its temporal dead zone — touching the store there throws.
//   - M7: `setTheme` keeps mirroring the legacy `cym-theme` key so downgrading
//     to an older build does not lose the theme choice.
const PREFS_KEY = "cym-prefs";
const LEGACY_THEME_KEY = "cym-theme";

/** Subset of the store that is actually written to disk. Everything else
 *  (mesh data, undo history, transient UI state) is deliberately excluded. */
interface PersistedPrefs extends WorkspacePreferences {
  theme: "dark" | "light";
  language: Lang;
  shadingMode: "flat" | "shaded";
  brushRadius: number;
  brushStrength: number;
  brushFalloff: "linear" | "smooth" | "step";
  gradientStops: GradientColor[];
  currentColor: [number, number, number, number];
  snapEnabled: boolean;
  lastExportSelection: PersistedExportSelection | null;
  // Intelligent-segmentation prefs (see the AppStore field comments above).
  lastAlgorithmParams: AlgorithmParams | null;
  lastSegmentKind: AlgorithmKind | null;
  experimentalFeatures: Record<ExperimentalFeatureId, boolean>;
}

/** Initial theme when no persisted payload exists: legacy key → OS preference
 *  → dark. All storage/matchMedia access is guarded; this project has no
 *  ErrorBoundary, so a throw here would white-screen the app. */
function initialTheme(): "dark" | "light" {
  try {
    const stored = localStorage.getItem(LEGACY_THEME_KEY);
    if (stored === "light" || stored === "dark") return stored;
  } catch {
    /* storage unavailable — fall through */
  }
  try {
    if (
      typeof window !== "undefined" &&
      window.matchMedia &&
      window.matchMedia("(prefers-color-scheme: light)").matches
    ) {
      return "light";
    }
  } catch {
    /* matchMedia unavailable */
  }
  return "dark";
}

function mirrorLegacyTheme(t: "dark" | "light") {
  try {
    localStorage.setItem(LEGACY_THEME_KEY, t);
  } catch {
    /* ignore persist failure */
  }
}

// M4: in-memory fallback so persist always completes even without localStorage.
const memoryBacking = new Map<string, string>();
const memoryStorage: StateStorage = {
  getItem: (name) => memoryBacking.get(name) ?? null,
  setItem: (name, value) => {
    memoryBacking.set(name, value);
  },
  removeItem: (name) => {
    memoryBacking.delete(name);
  },
};

function pickStorage(): StateStorage {
  try {
    const probe = "__cym_probe__";
    localStorage.setItem(probe, "1");
    localStorage.removeItem(probe);
    return localStorage;
  } catch {
    return memoryStorage;
  }
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/**
 * Narrow backend segment metadata to the fields the store keeps.
 *
 * This projection existed verbatim in three places, which made it three chances
 * to forget one when the Rust DTO grows a field — the copy is a *filter*, not a
 * spread, so anything new is dropped in silence and only shows up as a value
 * that is always undefined in the UI. One function means adding a field is one
 * edit, and the omission is at least visible in a single place.
 */
const projectSegments = (segments: Segment[]): Segment[] =>
  segments.map((s) => ({
    id: s.id,
    name: s.name,
    color: s.color,
    faceCount: s.faceCount,
  }));

/** M5: whitelist + range validation applied on every rehydrate. A corrupted or
 *  hand-edited payload can only ever degrade to the in-code defaults, never
 *  produce NaN sliders, unknown enum values or a broken color tuple. */
function mergePrefs(persisted: unknown, current: AppStore): AppStore {
  const p = (persisted ?? {}) as Partial<PersistedPrefs>;
  const next: AppStore = { ...current };

  if (p.motionLevel === "full" || p.motionLevel === "reduced" || p.motionLevel === "off") next.motionLevel = p.motionLevel;
  if (typeof p.paletteCollapsed === "boolean") next.paletteCollapsed = p.paletteCollapsed;
  if (typeof p.studioMinimal === "boolean") next.studioMinimal = p.studioMinimal;
  if (p.renderQuality === "economy" || p.renderQuality === "standard" || p.renderQuality === "high") next.renderQuality = p.renderQuality;
  if (typeof p.compactTools === "boolean") next.compactTools = p.compactTools;
  if (Array.isArray(p.pinnedTools)) next.pinnedTools = [...new Set(p.pinnedTools.filter(t => Object.values(PaintTool).includes(t) && t !== PaintTool.View))];
  if (Array.isArray(p.recentFiles)) next.recentFiles = [...new Set(p.recentFiles.filter(path => typeof path === "string" && path))].slice(0, 5);
  if (typeof p.guideEnabled === "boolean") next.guideEnabled = p.guideEnabled;
  if (typeof p.tooltipsEnabled === "boolean") next.tooltipsEnabled = p.tooltipsEnabled;
  if (Array.isArray(p.guideSeen)) next.guideSeen = [...new Set(p.guideSeen.filter(id => typeof id === "string"))];

  if (p.theme === "dark" || p.theme === "light") next.theme = p.theme;
  if (p.language === "zh" || p.language === "en") next.language = p.language;
  if (p.shadingMode === "flat" || p.shadingMode === "shaded") next.shadingMode = p.shadingMode;
  if (p.brushFalloff === "linear" || p.brushFalloff === "smooth" || p.brushFalloff === "step") {
    next.brushFalloff = p.brushFalloff;
  }
  if (isNum(p.brushRadius)) next.brushRadius = clamp(p.brushRadius, 0.5, 200);
  if (isNum(p.brushStrength)) next.brushStrength = clamp(p.brushStrength, 0.1, 1.0);
  if (typeof p.snapEnabled === "boolean") next.snapEnabled = p.snapEnabled;
  if (Array.isArray(p.currentColor) && p.currentColor.length === 4 && p.currentColor.every(isNum)) {
    const c = p.currentColor.map((v) => clamp(Math.round(v), 0, 255));
    next.currentColor = [c[0], c[1], c[2], c[3]];
  }
  const stops = p.gradientStops;
  if (Array.isArray(stops) && stops.length >= MIN_GRADIENT_STOPS && stops.length <= MAX_GRADIENT_STOPS &&
      stops.every(c => Array.isArray(c) && c.length === 4 && c.every(isNum))) {
    next.gradientStops = stops.map(([r, g, b]) =>
      [clamp(Math.round(r), 0, 255), clamp(Math.round(g), 0, 255), clamp(Math.round(b), 0, 255), 255]);
  }
  // Value-range validation for the persisted export selection. A hand-edited
  // payload must never produce a dialog stuck on an unknown machine id, so
  // only structurally sound selections survive rehydration; anything else is
  // dropped and the dialog starts from defaults.
  if (p.lastExportSelection && typeof p.lastExportSelection === "object") {
    const s = p.lastExportSelection;
    if (
      typeof s.machineId === "string" &&
      s.machineId.length > 0 &&
      typeof s.nozzleDiameter === "string" &&
      s.nozzleDiameter.length > 0 &&
      typeof s.processName === "string" &&
      s.processName.length > 0 &&
      Array.isArray(s.filamentNames) &&
      s.filamentNames.every((f) => typeof f === "string") &&
      typeof s.targetSlicer === "string" &&
      (s.targetSlicer === "snapmaker_orca" || s.targetSlicer === "orcaslicer")
    ) {
      next.lastExportSelection = {
        machineId: s.machineId,
        nozzleDiameter: s.nozzleDiameter,
        processName: s.processName,
        filamentNames: s.filamentNames.slice(0, 8),
        targetSlicer: s.targetSlicer,
      };
    }
  }
  // Intelligent-segmentation prefs: a corrupted payload must never produce NaN
  // sliders or an unknown algorithm kind. sanitizeAlgorithmParams already clamps
  // every field to its valid range and falls back to in-code defaults; an
  // unknown lastSegmentKind is simply dropped so the panel falls back to its own
  // default. Either way the stored value only ever degrades, never breaks.
  if (p.lastAlgorithmParams && typeof p.lastAlgorithmParams === "object") {
    next.lastAlgorithmParams = sanitizeAlgorithmParams(p.lastAlgorithmParams);
  }
  if (isAlgorithmKind(p.lastSegmentKind)) {
    next.lastSegmentKind = p.lastSegmentKind;
  }
  // Experimental-feature switches: whitelist + type validation (unknown ids
  // and non-boolean values degrade to the in-code defaults — see
  // sanitizeExperimentalFeatures). MUST stay claimed here: this custom merge
  // silently drops unclaimed fields, so an unclaimed record would reset the
  // user's toggles on every launch.
  next.experimentalFeatures = sanitizeExperimentalFeatures(p.experimentalFeatures);
  return next;
}

function restoreGradientContext(context: GradientPaintContext) {
  return {
    gradientContext: context,
    activeTool: context.tool,
    gradientEnabled: true,
    gradientStops: context.stops,
    brushRadius: context.radius,
    seedPickMode: false,
    seedEraseMode: false,
    showSavedGradientGuide: false,
  };
}

const createAppState: StateCreator<AppStore, [], []> = (set, get) => ({
  meshData: null,
  tabs: [],
  activeTabId: null,
  tabEpoch: 0,
  tabViews: {},
  isLoaded: false,
  projectPath: null,
  importSourcePath: null,
  importBusy: false,
  saveBusy: false,
  pendingImportPath: null,
  pendingCloseTabId: null,

  activeTool: PaintTool.View,
  brushRadius: 2.0,
  brushStrength: 0.8,
  brushFalloff: "smooth",
  gradientEnabled: false,
  gradientStops: DEFAULT_GRADIENT_STOPS,
  gradientContext: null,
  hasGradientPaint: false,
  showSavedGradientGuide: false,
  shadingMode: "shaded",
  theme: initialTheme(),
  motionLevel: "full",
  paletteCollapsed: false,
  studioMinimal: false,
  renderQuality: "standard",
  compactTools: false,
  pinnedTools: [],
  recentFiles: [],
  guideEnabled: true,
  tooltipsEnabled: true,
  guideSeen: [],
  setMotionLevel: motionLevel => set({ motionLevel }),
  setPaletteCollapsed: paletteCollapsed => set({ paletteCollapsed }),
  setStudioMinimal: studioMinimal => set({ studioMinimal }),
  setRenderQuality: renderQuality => set({ renderQuality }),
  setCompactTools: compactTools => set({ compactTools }),
  setPinnedTools: pinnedTools => set({ pinnedTools }),
  rememberFile: path => set(s => ({ recentFiles: [path, ...s.recentFiles.filter(p => p !== path)].slice(0, 5) })),
  forgetFile: path => set(s => ({ recentFiles: s.recentFiles.filter(p => p !== path) })),
  setGuideEnabled: guideEnabled => set({ guideEnabled }),
  setTooltipsEnabled: tooltipsEnabled => set({ tooltipsEnabled }),
  markGuideSeen: id => {
    if (!get().guideSeen.includes(id)) set(s => ({ guideSeen: [...s.guideSeen, id] }));
  },

  currentColor: [255, 0, 0, 255],

  segments: [],
  selectedSegment: null,
  hoveredSegment: null,
  inspectorHover: null,
  undoLassoPoint: null,
  clearLassoDraft: null,
  showViewportDiagnostics: false,
  mergePicked: [],
  hiddenSegments: new Set<number>(),
  viewSelectedRegions: [],
  snapEnabled: false,
  segmentView: false,
  toast: null,

  canUndo: false,
  canRedo: false,

  // Default UI language follows the OS locale: Chinese locales keep Chinese,
  // everything else falls back to English. An explicitly chosen language is
  // persisted and wins over this default (see mergePrefs).
  language: navigator.language?.toLowerCase().startsWith("zh") ? "zh" : "en",

  paintDirty: false,

  // M8: stored as an i18n KEY, not a literal. Once `language` is persisted the
  // app can boot in English, and a hard-coded 中文 default would leak through.
  // StatusBar renders it via `t()`, which returns unknown keys verbatim, so
  // runtime messages pushed by setStatusMessage still display unchanged.
  statusMessage: "status.ready",
  debugLogOpen: false,
  experimentalFeatures: { ...DEFAULT_EXPERIMENTAL_FEATURES },
  historyPanelOpen: false,
  usedColourHover: null,
  paintSourceHoverFaces: null,
  pendingPaintResult: null,
  historyVersion: 0,
  isLoading: false,
  importProgress: 0,
  importStage: "",
  importError: null,

  lastPaintDebug: null,
  hoverProbe: null,
  lastExportSelection: null,
  lastAlgorithmParams: null,
  lastSegmentKind: null,

  loadingKind: "import",
  segmentProgress: 0,
  segmentStage: "",
  segmentStageKind: null,

  setMeshData: (data, preserveProjectPath = false) =>
    set((previous) => ({
      meshData: data,
      tabs: (data.tabs ?? []).map(tab => ({ ...tab, dirty: tab.dirty || previous.tabs.find(old => old.id === tab.id)?.dirty || (tab.id === previous.activeTabId && previous.paintDirty) })),
      activeTabId: data.tabId ?? null,
      tabEpoch: previous.tabEpoch + 1,
      tabViews: Object.fromEntries((data.tabs ?? []).map(tab => [tab.id, tab.id === previous.activeTabId ? [...previous.hiddenSegments] : previous.tabViews[tab.id] ?? []])),
      isLoaded: true,
      projectPath: preserveProjectPath ? previous.projectPath : null,
      canUndo: data.canUndo ?? false,
      canRedo: data.canRedo ?? false,
      hasGradientPaint: data.hasGradientPaint ?? false,
      ...(data.gradientContext && !data.texturePainting
        ? restoreGradientContext(data.gradientContext)
        : { gradientContext: null, gradientEnabled: false, showSavedGradientGuide: false }),
      paintDirty: Boolean(data.tabs?.find(tab => tab.id === data.tabId)?.dirty || previous.tabs.find(tab => tab.id === data.tabId)?.dirty || (data.tabId != null && data.tabId === previous.activeTabId && previous.paintDirty)),
      selectedSegment: null,
      hoveredSegment: null,
      inspectorHover: null,
      undoLassoPoint: null,
      clearLassoDraft: null,
      segmentView: data.segments.length > 0 && previous.segmentView,
      segmentViewHint: false,
      pendingPaintResult: null,
      paintSourceHoverFaces: null,
      lastPaintDebug: null,
      hoverProbe: null,
      seedPoints: [],
      suggestedSeeds: [],
      planarRegions: [],
      multiviewRegions: [],
      crossSectionRegions: [],
      eyeRegions: [],
      // Fresh model → a pending merge multi-select is stale by construction
      // (its labels belonged to the previous mesh). 0.1.1 clears load-time
      // transient state here rather than via a dedicated reset action.
      mergePicked: [],
      // Issue #24: visibility is per-model view state — a fresh model starts
      // with every region visible.
      hiddenSegments: new Set(data.tabId != null && data.tabId === previous.activeTabId ? previous.hiddenSegments : data.tabId == null ? [] : previous.tabViews[data.tabId] ?? []),
      viewSelectedRegions: [],
      segments: projectSegments(data.segments),
      statusMessage: translate("status.loaded", get().language, data.faceCount.toLocaleString()),
    })),

  setProjectPath: (path) => set(path ? { projectPath: path, importSourcePath: null } : { projectPath: null }),

  updateSegmentLabels: (labels, segments, faceColors) =>
    set((state) => ({
      paintDirty: true,
      meshData:
        state.meshData
          ? {
              ...state.meshData,
              segmentLabels: labels,
              // segments metadata must live inside meshData so that Fill routing
              // (usePaintTool), segment hover highlight (Viewport.tsx), and any
              // future consumer reading meshData can resolve segment info.
              // Previously only written to top-level state slice — always []
              // there (iteration 22 fix: B6 root cause of "Fill acts like brush").
              segments: projectSegments(segments),
              // Apply updated face colors when provided (length must match).
              ...(faceColors && faceColors.length === state.meshData.faceColors.length
                ? { faceColors }
                : {}),
            }
          : null,
      // Top-level segments slice kept for SegmentsPanel / other UI consumers
      // that read it independently of meshData.
      segments: projectSegments(segments),
    })),

  // Metadata-only refresh. Both slices are written for the same reason
  // `updateSegmentLabels` writes both: Fill routing and the hover highlight
  // read `meshData.segments`, while the region panel reads the top-level one,
  // and a rename that reached only one of them would show two different names
  // for the same region depending on where you looked.
  setSegmentMetadata: (segments) =>
    set((state) => ({
      meshData: state.meshData
        ? { ...state.meshData, segments: projectSegments(segments) }
        : null,
      segments: projectSegments(segments),
    })),

  applyFaceColors: (updatedFaces, updatedColors) => {
    const md = get().meshData;
    if (!md) return;
    const fc = md.faceColors;
    const n = Math.min(updatedFaces.length, updatedColors.length);
    for (let i = 0; i < n; i++) {
      const o = updatedFaces[i] * 4;
      if (o < 0 || o + 3 >= fc.length) continue;
      const c = updatedColors[i];
      fc[o] = c[0];
      fc[o + 1] = c[1];
      fc[o + 2] = c[2];
      fc[o + 3] = c[3] ?? 255;
    }
    // In-place color mutation must still flag unsaved work (issue #7). Nothing
    // subscribes to paintDirty during painting, so this adds no re-render cost.
    set({ paintDirty: true });
  },

  // Tools are mutually exclusive. Switching tools must also wipe every
  // tool-local side-flag so a stale `seedPickMode=true` / `seedEraseMode=true`
  // can never route the next pointer event through the wrong handler (this was
  // the iteration-X bug where clicking Lasso / Seed after exiting Seed with
  // Pick still armed looked like "the Fill state leaked"). Logging the old→new
  // transition makes future "multiple tools look active" reports debuggable
  // from the in-app purple DebugLogViewer (F12 has no DevTools in release).
  setActiveTool: (tool) => {
    const prev = get().activeTool;
    if (prev === tool) return; // idempotent — no-op on repeated clicks
    log.info("store", "setActiveTool", { from: prev, to: tool });
    set({
      activeTool: tool,
      // Disarm every tool-local flag so the destination tool starts clean.
      seedPickMode: false,
      seedEraseMode: false,
      showSavedGradientGuide: false,
    });
  },
  setBrushRadius: (r) => set({ brushRadius: clamp(r, 0.5, 200), showSavedGradientGuide: false }),
  // M3: clamp to the BrushSettings slider range so a persisted/scripted value
  // can never produce a thumb position the user cannot reproduce by dragging.
  setBrushStrength: (s) => set({ brushStrength: clamp(s, 0.1, 1.0) }),
  setBrushFalloff: (f) => set({ brushFalloff: f }),
  setGradientEnabled: (gradientEnabled) => set({ gradientEnabled, showSavedGradientGuide: false }),
  setGradientStops: (gradientStops) => set({ gradientStops, showSavedGradientGuide: false }),
  rememberGradientContext: (gradientContext) => set({ gradientContext, hasGradientPaint: true, showSavedGradientGuide: false }),
  syncProjectionOwnership: (hasProjectionPaint) => set(state => {
    if (!state.meshData || hasProjectionPaint === undefined || !!state.meshData.hasProjectionPaint === hasProjectionPaint) return state;
    return { meshData: { ...state.meshData, hasProjectionPaint } };
  }),
  restoreHistoryGradient: (context, hasGradientPaint) => set(state => ({
    hasGradientPaint: hasGradientPaint ?? state.hasGradientPaint,
    ...(context
      ? restoreGradientContext(context)
      : context === null && state.gradientContext
        // Undo removes the saved gesture. The next stroke still uses the chosen brush.
        ? { gradientContext: null, showSavedGradientGuide: false }
        : {}),
  })),
  setSavedGradientGuide: (showSavedGradientGuide) => set({ showSavedGradientGuide }),
  setShadingMode: (m) => set({ shadingMode: m }),
  setTheme: (t) => {
    mirrorLegacyTheme(t); // M7: keep the legacy key readable by older builds
    set({ theme: t });
  },
  setCurrentColor: (c) => set({ currentColor: c }),
  setSegments: (segments) => set({ segments }),
  setSelectedSegment: (id) => set({ selectedSegment: id }),
  setHoveredSegment: (id) => set({ hoveredSegment: id }),
  // `selectedSegment` follows the anchor so the viewport highlight and the
  // merge bar's "merge into X" always name the same region. An emptied list
  // (last label removed) leaves `selectedSegment` alone, matching the
  // clear-not-deselect rule documented on `clearMergePicked`.
  toggleMergePicked: (label) => {
    const prev = get().mergePicked;
    const next = prev.includes(label)
      ? prev.filter((x) => x !== label)
      : [...prev, label];
    if (next.length > 0) set({ mergePicked: next, selectedSegment: next[0] });
    else set({ mergePicked: next });
  },
  clearMergePicked: () => set({ mergePicked: [] }),
  setMergePicked: (list) => set({ mergePicked: list }),
  setHiddenSegments: (hiddenSegments) => set(state => {
    const [picked] = state.mergePicked;
    const restored = state.mergePicked.length === 1 && state.selectedSegment === null &&
      state.hiddenSegments.has(picked) && !hiddenSegments.has(picked) && state.segments.some(region => region.id === picked);
    return { hiddenSegments, selectedSegment: restored ? picked : state.selectedSegment };
  }),
  setViewSelectedRegions: (v) => set({ viewSelectedRegions: v }),
  setSnapEnabled: (enabled) => set({ snapEnabled: enabled }),
  setSegmentView: (enabled) =>
    set((s) => ({
      segmentView: enabled,
      // Honoring the post-fuse suggestion clears it; switching the view OFF
      // must not resurrect an already-dismissed hint.
      segmentViewHint: enabled ? false : s.segmentViewHint,
    })),
  segmentViewHint: false,
  requestSegmentViewHint: () => set((s) => ({ segmentViewHint: !s.segmentView })),
  dismissSegmentViewHint: () => set({ segmentViewHint: false }),
  viewResetTick: 0,
  bumpViewReset: () => set((state) => ({ viewResetTick: state.viewResetTick + 1 })),
  setToast: (msg) => set({ toast: msg }),
  setHistoryFlags: (canUndo, canRedo) => set((st) => ({ canUndo, canRedo, historyVersion: st.historyVersion + 1 })),
  // Optimistic: a successful paint stroke always creates a history entry, so undo
  // becomes available; meanwhile it invalidates any redo branch on the backend.
  markHistoryDirty: () => set((st) => ({ canUndo: true, canRedo: false, historyVersion: st.historyVersion + 1 })),
  resetHistory: () => set((st) => ({ canUndo: false, canRedo: false, historyVersion: st.historyVersion + 1 })),
  setStatusMessage: (msg) => set({ statusMessage: msg }),
  setDebugLogOpen: (v) => set({ debugLogOpen: v }),
  setExperimentalFeature: (id, on) => {
    set((s) => ({
      experimentalFeatures: { ...s.experimentalFeatures, [id]: on },
    }));
    // Hiding a detector must leave nothing dangling: its region pools still
    // drive the Viewport boundary lines and the SeedPanel hints long after
    // the detection ran. Clearing here (not in the dialog) keeps the
    // "toggle off ⇒ no effect" guarantee in one place. suggestedSeeds are
    // deliberately NOT force-cleared — they are user-manageable via the kept
    // 清空推荐 button, and a checkbox must not silently wipe user data.
    if (!on) {
      const s = get();
      if (id === "seedDetectPlanar") s.clearPlanarRegions();
      if (id === "seedDetectMultiview") s.clearMultiviewRegions();
      if (id === "seedDetectCrossSection") s.clearCrossSectionRegions();
    }
  },
  setHistoryPanelOpen: (v) => set({ historyPanelOpen: v }),
  setUsedColourHover: (rgb) => set({ usedColourHover: rgb }),
  setPaintSourceHoverFaces: (faces) => set({ paintSourceHoverFaces: faces }),
  setPendingPaintResult: (r) => set({ pendingPaintResult: r }),

  seedPoints: [],
  addSeedPoint: (p) => set((s) => ({ seedPoints: [...s.seedPoints, p] })),
  clearSeedPoints: () => set({ seedPoints: [] }),
  seedEraseMode: false,
  removeSeedPoint: (index) =>
    set((s) => ({ seedPoints: s.seedPoints.filter((_, i) => i !== index) })),
  setSeedEraseMode: (v) => set({ seedEraseMode: v }),
  seedPickMode: false,
  setSeedPickMode: (v) => set({ seedPickMode: v }),
  segmentMode: "auto",
  setSegmentMode: (m) => {
    log.info("store", "setSegmentMode", { mode: m });
    set({ segmentMode: m });
    // The two techniques are INCOMPATIBLE by design: auto (fuse) ignores
    // seeds entirely, manual (grow) ignores the fuse vote. Say so on every
    // switch instead of leaving the user to discover it (acceptance round 2,
    // feedback #2).
    get().setStatusMessage(
      m === "manual" ? "seed.switchManual" : "seed.switchAuto"
    );
  },
  suggestedSeeds: [],
  setSuggestedSeeds: (seeds) => {
    log.info("store", "setSuggestedSeeds", { count: seeds.length, first: seeds[0] });
    set({ suggestedSeeds: seeds });
  },
  acceptSuggestedSeed: (index) => {
    log.info("store", "acceptSuggestedSeed enter", { index });
    set((s) => {
      const picked = s.suggestedSeeds[index];
      if (!picked) {
        log.warn("store", "acceptSuggestedSeed: index out of range", {
          index,
          count: s.suggestedSeeds.length,
        });
        return {};
      }
      log.info("store", "acceptSuggestedSeed: promoting suggestion to real seed", {
        x: picked.x.toFixed(3),
        y: picked.y.toFixed(3),
        z: picked.z.toFixed(3),
      });
      return {
        seedPoints: [...s.seedPoints, picked],
        suggestedSeeds: s.suggestedSeeds.filter((_, i) => i !== index),
      };
    });
  },
  clearSuggestedSeeds: () => set({ suggestedSeeds: [] }),
  planarRegions: [],
  planarRegionsVisible: true,
  togglePlanarRegionsVisible: () =>
    set((s) => ({ planarRegionsVisible: !s.planarRegionsVisible })),
  setPlanarRegions: (regions) => {
    log.info("store", "setPlanarRegions", { count: regions.length });
    set({ planarRegions: regions });
  },
  clearPlanarRegions: () => set({ planarRegions: [] }),
  multiviewRegions: [],
  multiviewRegionsVisible: true,
  toggleMultiviewRegionsVisible: () =>
    set((s) => ({ multiviewRegionsVisible: !s.multiviewRegionsVisible })),
  setMultiviewRegions: (regions) => {
    log.info("store", "setMultiviewRegions", { count: regions.length });
    set({ multiviewRegions: regions });
  },
  clearMultiviewRegions: () => set({ multiviewRegions: [] }),
  crossSectionRegions: [],
  crossSectionRegionsVisible: true,
  toggleCrossSectionRegionsVisible: () =>
    set((s) => ({ crossSectionRegionsVisible: !s.crossSectionRegionsVisible })),
  setCrossSectionRegions: (regions) => {
    log.info("store", "setCrossSectionRegions", { count: regions.length });
    set({ crossSectionRegions: regions });
  },
  clearCrossSectionRegions: () => set({ crossSectionRegions: [] }),
  eyeRegions: [],
  eyeRegionsVisible: true,
  toggleEyeRegionsVisible: () =>
    set((s) => ({ eyeRegionsVisible: !s.eyeRegionsVisible })),
  setEyeRegions: (regions) => {
    log.info("store", "setEyeRegions", { count: regions.length });
    set({ eyeRegions: regions });
  },
  clearEyeRegions: () => set({ eyeRegions: [] }),
  setOnlyVisible: (which) => {
    // null = 全部恢复；指定层 = 只保留它。
    set({
      planarRegionsVisible: which === null || which === "planar",
      multiviewRegionsVisible: which === null || which === "multiview",
      crossSectionRegionsVisible: which === null || which === "crosssection",
      eyeRegionsVisible: which === null || which === "eye",
    });
  },
  setLoading: (loading) => set({ isLoading: loading }),
  setImportProgress: (progress, stage) => set({ importProgress: progress, importStage: stage }),
  setImportError: (message) => set({ importError: message }),
  setLanguage: (lang) => set({ language: lang }),
  markPaintExported: () => set(state => ({ paintDirty: false, tabs: state.tabs.map(tab => ({ ...tab, dirty: false })) })),
  setLastPaintDebug: (s) => set({ lastPaintDebug: s }),
  setHoverProbe: (s) => set({ hoverProbe: s }),
  setLastExportSelection: (s) => set({ lastExportSelection: s }),
  setLastAlgorithmParams: (p) => set({ lastAlgorithmParams: p }),
  setLastSegmentKind: (k) => set({ lastSegmentKind: k }),
  setSegmentProgress: (progress, stage) =>
    set({ segmentProgress: progress, segmentStage: stage }),
  setSegmentStageKind: (kind) => set({ segmentStageKind: kind }),
  setLoadingKind: (kind) => set({ loadingKind: kind }),
});

export const useAppStore = create<AppStore>()(
  persist<AppStore, [], [], PersistedPrefs>(createAppState, {
    name: PREFS_KEY,
    version: 1,
    storage: createJSONStorage<PersistedPrefs>(pickStorage),
    // Whitelist — anything not listed here is intentionally session-scoped.
    // Excluded on purpose: meshData / isLoaded / segments / canUndo / canRedo
    // (runtime history flags, not durable prefs), activeTool / selectedSegment /
    // hoveredSegment / segmentView / toast / statusMessage / isLoading /
    // importProgress / importStage / lastPaintDebug (transient UI state).
    partialize: (s) => ({
      theme: s.theme,
      motionLevel: s.motionLevel,
      paletteCollapsed: s.paletteCollapsed,
      studioMinimal: s.studioMinimal,
      renderQuality: s.renderQuality,
      compactTools: s.compactTools,
      pinnedTools: s.pinnedTools,
      recentFiles: s.recentFiles,
      guideEnabled: s.guideEnabled,
      tooltipsEnabled: s.tooltipsEnabled,
      guideSeen: s.guideSeen,
      language: s.language,
      shadingMode: s.shadingMode,
      brushRadius: s.brushRadius,
      brushStrength: s.brushStrength,
      brushFalloff: s.brushFalloff,
      gradientStops: s.gradientStops,
      currentColor: s.currentColor,
      snapEnabled: s.snapEnabled,
      lastExportSelection: s.lastExportSelection,
      lastAlgorithmParams: s.lastAlgorithmParams,
      lastSegmentKind: s.lastSegmentKind,
      experimentalFeatures: s.experimentalFeatures,
    }),
    merge: mergePrefs,
  })
);
