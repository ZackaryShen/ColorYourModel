import { WorkspaceIcon } from "./WorkspaceIcon";
import { listenViewportKeydown } from "../utils/viewportKeyboard";
import { isCurrentTabResult, captureTabOwnership, isCurrentTabOwnership } from "../utils/tabCommand";
import { queueHistoryAction } from "../hooks/useHistory";
import { faceSeed } from "../utils/faceSeed";
import { useEffect, useRef, useState, type RefObject } from "react";
import { useSeedDock } from "./useSeedDock";
import "./seedPanel.css";
import { useAppStore } from "../store/appStore";
import { PaintTool, SeedPoint } from "../types/mesh";
import { DEFAULT_FUSE_ANGLE, useTauriCommand } from "../hooks/useTauriCommand";
import { useT } from "../i18n";
import { log } from "../utils/logger";
import { resetGateTransition, type ResetPhase } from "../utils/resetGate";
import { ResetConfirmDialog } from "./ResetConfirmDialog";

type FuseDebugPayload = {
  channels?: {
    planar?: number;
    multiview?: number;
    dihedral?: number;
    eye?: number;
  };
  rawComponents?: number;
  cutThreshold?: number;
  minRegionFaces?: number;
  edgeTotal?: number;
  edgeCut?: number;
  planarVoteEdges?: number;
  planarCutVotes?: number;
  multiviewVoteEdges?: number;
  multiviewCutVotes?: number;
  dihedralCutVotes?: number;
  eyeCutVotes?: number;
  regionSizeMin?: number;
  regionSizeMax?: number;
  regionSizeMedian?: number;
  regionsBeforeMerge?: number;
  regionsAfterMerge?: number;
  mergePasses?: number;
  minFaces?: number;
  tinyRegionsBeforeMerge?: number;
};

// In-code defaults for the significance weights. When the weight-slider rows
// are hidden (experimental seedWeightSliders off), onRecommend degrades to
// these instead of leaking pre-hide slider values — same discipline as the
// P0 effectiveResegKind derivation.
const DEFAULT_CURV_WEIGHT = 1.0;
const DEFAULT_CONC_WEIGHT = 1.0;

/// Seeded-watershed control panel (iteration 50). Shown while the Seed tool is
/// active. The user places seed points on the mesh (handled in Viewport), and
/// this panel tunes the barrier angle, toggles the optimizer, and triggers grow.
///
/// Drift history: iteration 78 — adds a "Pick a partition" sub-mode
/// (mutually exclusive with the existing erase sub-mode). While ON, clicking a
/// face on the mesh sets `selectedSegment` to that face's label and
/// auto-exits pick mode — the direct in-context path for "select this region
/// and run eye detect", replacing the old "open SegmentsPanel and click a
/// row" detour.
export function SeedPanel({viewport}: {viewport?: RefObject<HTMLDivElement>} = {}) {
  const dock = useSeedDock(viewport);
  const t = useT();
  const seedPoints = useAppStore((s) => s.seedPoints);
  const clearSeedPoints = useAppStore((s) => s.clearSeedPoints);
  const seedEraseMode = useAppStore((s) => s.seedEraseMode);
  const setSeedEraseMode = useAppStore((s) => s.setSeedEraseMode);
  const seedPickMode = useAppStore((s) => s.seedPickMode);
  const setSeedPickMode = useAppStore((s) => s.setSeedPickMode);
  const segmentMode = useAppStore((s) => s.segmentMode);
  const setSegmentMode = useAppStore((s) => s.setSegmentMode);
  const suggestedSeeds = useAppStore((s) => s.suggestedSeeds);
  const setSuggestedSeeds = useAppStore((s) => s.setSuggestedSeeds);
  const clearSuggestedSeeds = useAppStore((s) => s.clearSuggestedSeeds);
  const planarRegions = useAppStore((s) => s.planarRegions);
  const setPlanarRegions = useAppStore((s) => s.setPlanarRegions);
  const clearPlanarRegions = useAppStore((s) => s.clearPlanarRegions);
  const planarRegionsVisible = useAppStore((s) => s.planarRegionsVisible);
  const togglePlanarRegionsVisible = useAppStore((s) => s.togglePlanarRegionsVisible);
  const multiviewRegions = useAppStore((s) => s.multiviewRegions);
  const setMultiviewRegions = useAppStore((s) => s.setMultiviewRegions);
  const clearMultiviewRegions = useAppStore((s) => s.clearMultiviewRegions);
  const multiviewRegionsVisible = useAppStore((s) => s.multiviewRegionsVisible);
  const toggleMultiviewRegionsVisible = useAppStore((s) => s.toggleMultiviewRegionsVisible);
  const crossSectionRegions = useAppStore((s) => s.crossSectionRegions);
  const setCrossSectionRegions = useAppStore((s) => s.setCrossSectionRegions);
  const clearCrossSectionRegions = useAppStore((s) => s.clearCrossSectionRegions);
  const crossSectionRegionsVisible = useAppStore((s) => s.crossSectionRegionsVisible);
  const toggleCrossSectionRegionsVisible = useAppStore((s) => s.toggleCrossSectionRegionsVisible);
  const eyeRegions = useAppStore((s) => s.eyeRegions);
  const setEyeRegions = useAppStore((s) => s.setEyeRegions);
  const clearEyeRegions = useAppStore((s) => s.clearEyeRegions);
  const eyeRegionsVisible = useAppStore((s) => s.eyeRegionsVisible);
  const toggleEyeRegionsVisible = useAppStore((s) => s.toggleEyeRegionsVisible);
  const selectedSegment = useAppStore((s) => s.selectedSegment);
  const setOnlyVisible = useAppStore((s) => s.setOnlyVisible);
  // Experimental-feature gates (Preferences dialog, default all false): the
  // detector rows and the weight sliders below render only when opted in.
  const experimentalFeatures = useAppStore((s) => s.experimentalFeatures);
  const showPlanarDetect = experimentalFeatures.seedDetectPlanar;
  const showMultiviewDetect = experimentalFeatures.seedDetectMultiview;
  const showCrossSectionDetect = experimentalFeatures.seedDetectCrossSection;
  const showWeightSliders = experimentalFeatures.seedWeightSliders;
  const showEyeDetect = experimentalFeatures.seedEyeDetect;
  const meshData = useAppStore((s) => s.meshData);
  const setStatusMessage = useAppStore((s) => s.setStatusMessage);
  const setActiveTool = useAppStore((s) => s.setActiveTool);
  const { seedGrow, recommendSeeds, detectPlanarRegions, detectMultiViewRegions, detectCrossSectionRegions, detectEyeRegions, detectEyeRegionsAuto, fuseSegmentation, resetSegmentation } = useTauriCommand();

  // Iteration 66: give the panel an obvious "I'm done here" exit affordance.
  // The × button on the title row and the Esc key both switch back to View.
  // Seed / ghost / algorithm region state is left in the store so re-entering
  // the Seed tool restores the in-progress workflow.
  const closePanel = () => {
    log.info("SeedPanel", "closePanel → View");
    setSeedPickMode(false); // disarm before unmount so re-entering Seed tool doesn't start in Pick
    setActiveTool(PaintTool.View);
  };
  // Issue #28: destructive reset is gated by the in-app confirm dialog,
  // whose lifecycle this phase state drives (see utils/resetGate).
  const [resetPhase, setResetPhase] = useState<ResetPhase>("idle");
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        // While the reset confirm (#28) is engaged, Esc belongs to the
        // dialog — swallowing it here would unmount the panel and the
        // dialog with it (mid-flight the user would lose the 清空中… state).
        if (resetPhase !== "idle") return;
        log.info("SeedPanel", "Esc pressed → View");
        setSeedPickMode(false); // same disarm reason as closePanel
        setActiveTool(PaintTool.View);
      }
    };
    return listenViewportKeydown(onKey);
  }, [setActiveTool, resetPhase]);

  const [barrierDeg, setBarrierDeg] = useState(45);
  const [optimizer, setOptimizer] = useState(false);
  const [growing, setGrowing] = useState(false);
  const [recommending, setRecommending] = useState(false);
  const [suggestCount, setSuggestCount] = useState(12);
  const [curvWeight, setCurvWeight] = useState(DEFAULT_CURV_WEIGHT);
  const [concWeight, setConcWeight] = useState(DEFAULT_CONC_WEIGHT);
  const [detecting, setDetecting] = useState(false);
  const [detectingEye, setDetectingEye] = useState(false);
  const [fusing, setFusing] = useState(false);
  // 0° floor (probed: 0° terminates in ~46s on godzilla/1.5M, 82 regions).
  // Default 5° since 2026-10-04 (先生 product decision; was 2°). History to
  // keep honest: the old 5° *floor* once kept the whole smooth-sculpt body in
  // one 86.7% region because sculpt folds spread their turning over many
  // sub-5° edges; at 2° the same fuse pipeline returns 73 regions (largest
  // 13%) on Godzilla and 75 on pug, and does NOT over-split clean hard-surface
  // models (ring-stand 64 vs 110 regions, cyberpunk-mask 76 vs 82). A 5°
  // DEFAULT is a different trade — the floor stays 0°, so sculpted-figure
  // users can still dial back to 2-3° (the slider hint teaches exactly that).
  // See segment::godzilla_soft_fold_feasibility / fuse_floor_e2e.
  const [dihedralDeg, setDihedralDeg] = useState(DEFAULT_FUSE_ANGLE);


  const fuseDetails = useRef<FuseDebugPayload | null>(null);
  const fuseOwner = useRef<ReturnType<typeof captureTabOwnership> | null>(null);
  useEffect(() => {
    let unlisten: (() => void) | null = null;
    let cancelled = false;
    (async () => {
      try {
        const { listen } = await import("@tauri-apps/api/event");
        if (cancelled) return;
        const h = await listen<FuseDebugPayload>("fuse-debug", (e) => {
          if (cancelled || !fuseOwner.current || !isCurrentTabOwnership(fuseOwner.current)) return;
          const p = e.payload;
          // Iteration 82: ship the structured breakdown into the in-app
          // debug-log ring buffer (renders in the purple DebugLogViewer
          // panel) AND the browser console. The transient status bar line
          // scrolls away on the next action, so a durable, copyable log
          // entry is the only way to read *why* the button produced e.g.
          // 535 regions on a smooth model.
          const c = p.channels ?? {};
          const msg =
            `[fuse-debug] regions=${p.rawComponents} ` +
            `channels[planar=${c.planar} multiview=${c.multiview} dihedral=${c.dihedral} eye=${c.eye}] ` +
            `edges(cut/total)=${p.edgeCut}/${p.edgeTotal} ` +
            `votes[planar cut=${p.planarCutVotes}/${p.planarVoteEdges} ` +
            `multiview cut=${p.multiviewCutVotes}/${p.multiviewVoteEdges} ` +
            `dihedral=${p.dihedralCutVotes} eye=${p.eyeCutVotes}] ` +
            `regionSizes[min=${p.regionSizeMin} med=${p.regionSizeMedian} max=${p.regionSizeMax}] ` +
            `merge[before=${p.regionsBeforeMerge} after=${p.regionsAfterMerge} passes=${p.mergePasses} tiny=${p.tinyRegionsBeforeMerge} minFaces=${p.minFaces}] ` +
            `cutThreshold=${p.cutThreshold} minRegionFaces=${p.minRegionFaces}`;
          log.info("fuse-debug", msg, p);
          fuseDetails.current = p;
        });
        if (cancelled) h();
        else unlisten = h;
      } catch {
        /* non-Tauri context (unit tests): ignore */
      }
    })();
    return () => {
      cancelled = true;
      if (unlisten) unlisten();
    };
  }, []);

  // ── Sub-mode toggles (iteration 78) ────────────────────────────────────
  // Pick and Erase are mutually exclusive — turning one on auto-clears the
  // other. Without the auto-clear, both styles fight on the title row and the
  // user can't tell which sub-mode is active.
  const onToggleErase = () => {
    const next = !seedEraseMode;
    setSeedEraseMode(next);
    if (next) setSeedPickMode(false);
  };
  const onTogglePick = () => {
    const next = !seedPickMode;
    setSeedPickMode(next);
    if (next) setSeedEraseMode(false);
  };

  // Switching out of the Seed tool (Esc / ×) must not leave Pick mode armed —
  // otherwise re-entering Seed tool would silently start in pick mode and the
  // next mesh click would silently set selectedSegment without the user
  // asking for it. (Disarm also happens in closePanel / Esc handler above.)
  useEffect(() => {
    return () => setSeedPickMode(false);
  }, []);

  const onRecommend = async () => {
    // Hidden sliders must not leak pre-hide values into the backend call:
    // recommend with the in-code defaults when the slider rows are hidden.
    const effCurv = showWeightSliders ? curvWeight : DEFAULT_CURV_WEIGHT;
    const effConc = showWeightSliders ? concWeight : DEFAULT_CONC_WEIGHT;
    setRecommending(true);
    log.info("SeedPanel", "onRecommend click", {
      suggestCount,
      curvWeight: effCurv,
      concWeight: effConc,
    });
    try {
      const seeds = await recommendSeeds(suggestCount, effCurv, effConc);
      if (!isCurrentTabResult(seeds)) return;
      log.info("SeedPanel", "onRecommend received", { count: seeds.length });
      setSuggestedSeeds(seeds);
    } catch {
      // error already surfaced via status message in recommendSeeds
    } finally {
      setRecommending(false);
    }
  };

  // Layer 1 (docs/09): detect the mesh's continuous planar regions and feed
  // them in as advisory seed suggestions. Each region's representative seed is
  // pushed into the ghost-suggestion set (reuse iter58-64 accept path), and its
  // boundary outline is stored for the Viewport to draw. Thresholds follow the
  // cited defaults (angle 15° ≈ π/12, dist M/30); min region size scales with
  // mesh resolution so a 500k-face model doesn't emit 50 tiny patches.
  const onDetectPlanar = async () => {
    setDetecting(true);
    log.info("SeedPanel", "onDetectPlanar click");
    const faceCount = meshData?.faceCount ?? 0;
    const minFaces = Math.max(2, Math.floor(faceCount / 500));
    try {
      const regions = await detectPlanarRegions(15, 1 / 30, minFaces);
      if (!isCurrentTabResult(regions)) return;
      log.info("SeedPanel", "onDetectPlanar received", { regions: regions.length });
      setPlanarRegions(regions);
      setSuggestedSeeds(regions.map((r) => r.seed));
    } catch {
      // error already surfaced via status message in detectPlanarRegions
    } finally {
      setDetecting(false);
    }
  };

  // Layer 3 (docs/09): MultiView 3→2→3. Project the mesh from many views, grow
  // 2D-connected regions per view, back-project and cut a weighted match graph,
  // then feed each consensus cluster in as an advisory seed suggestion. This is
  // a *second opinion* evidence channel distinct from Layer 1 (planar): it may
  // agree or disagree; both are offered, never silently overriding. Thresholds:
  // 12 views, angle 20° (a touch looser than Layer 1's 15° because the per-view
  // projection already supplies the spatial-contact constraint), min region size
  // scales with mesh resolution, match_threshold 1 (agreed in ≥1 view).
  const onDetectMultiView = async () => {
    setDetecting(true);
    log.info("SeedPanel", "onDetectMultiView click");
    const faceCount = meshData?.faceCount ?? 0;
    const minFaces = Math.max(2, Math.floor(faceCount / 500));
    try {
      const regions = await detectMultiViewRegions(12, 20, minFaces, 1);
      if (!isCurrentTabResult(regions)) return;
      log.info("SeedPanel", "onDetectMultiView received", { regions: regions.length });
      setMultiviewRegions(regions);
      setSuggestedSeeds(regions.map((r) => r.seed));
    } catch {
      // error already surfaced via status message in detectMultiViewRegions
    } finally {
      setDetecting(false);
    }
  };

  // Layer 2 (docs/09): cross-section / ray-marching feature detection. Marches a
  // plane along each principal axis and reports the feature cross-sections
  // (where the cross-sectional profile changes sharply). This is *visual-only
  // evidence*: the green contours are drawn over the model so the user can SEE
  // where the shape steps/features are. It does NOT inject seeds into
  // `suggestedSeeds` / `seed_grow` — a slice is a plane, not a face, and Layer 2
  // is explicitly "不裁决" (not a verdict) in docs/09.
  const onDetectCrossSection = async () => {
    setDetecting(true);
    log.info("SeedPanel", "onDetectCrossSection click");
    try {
      const regions = await detectCrossSectionRegions(24, 0.5);
      if (!isCurrentTabResult(regions)) return;
      log.info("SeedPanel", "onDetectCrossSection received", { regions: regions.length });
      setCrossSectionRegions(regions);
    } catch {
      // error already surfaced via status message in detectCrossSectionRegions
    } finally {
      setDetecting(false);
    }
  };

  // Layer 5 (docs/10): eye-region semantic decomposition. The ROI is the set of
  // faces belonging to the CURRENTLY SELECTED partition — set either by clicking
  // a row in SegmentsPanel or (iteration 78) by the new Pick-for-Eye sub-mode
  // of the Seed tool. We derive the ROI faces from `segmentLabels` (the per-face
  // partition id array) intersected with `selectedSegment`; no extra backend
  // round-trip needed. The eye detector is read-only, so its regions are stored
  // purely for the Viewport overlay (like Layer 1/2/3).
  const onDetectEye = async () => {
    setDetectingEye(true);
    log.info("SeedPanel", "onDetectEye click", { selectedSegment });
    // Loud-without-flicker: surface the pre-condition failure to BOTH the JS
    // console AND the status bar (the status bar message gets overwritten by
    // other commands, but the console log is permanent and lets a user paste
    // the exact reason without staring at the panel).
    const md = meshData;
    if (selectedSegment === null || !md || !md.segmentLabels) {
      const msg = `[eye] no selected partition (selectedSegment=${selectedSegment}, mesh=${md ? "ok" : "null"}, labels=${md?.segmentLabels ? "ok" : "null"}). Click \"Pick a partition\" then click the eye-bounding region on the model.`;
      log.error("SeedPanel", "onDetectEye blocked: no selected partition", {
        selectedSegment,
        hasMesh: !!md,
        hasLabels: !!(md && md.segmentLabels),
      });
      // eslint-disable-next-line no-console
      console.error(msg);
      setStatusMessage(t("seed.eyeNeedSegment"));
      setDetectingEye(false);
      return;
    }
    const roiFaces: number[] = [];
    const labels = md.segmentLabels;
    for (let i = 0; i < labels.length; i++) {
      if (labels[i] === selectedSegment) roiFaces.push(i);
    }
    if (roiFaces.length < 1) {
      setStatusMessage(t("seed.eyeNeedFaces"));
      setDetectingEye(false);
      return;
    }
    try {
      const regions = await detectEyeRegions(roiFaces);
      if (!isCurrentTabResult(regions)) return;
      log.info("SeedPanel", "onDetectEye received", { regions: regions.length });
      setEyeRegions(regions);
    } catch {
      // error already surfaced via status message in detectEyeRegions
    } finally {
      setDetectingEye(false);
    }
  };

  // Stage 1: global eye detection without a user-supplied ROI. The result is
  // stored in the same `eyeRegions` slot and participates in fusion / growth.
  const onDetectEyeAuto = async () => {
    setDetectingEye(true);
    log.info("SeedPanel", "onDetectEyeAuto click");
    try {
      const regions = await detectEyeRegionsAuto();
      if (!isCurrentTabResult(regions)) return;
      log.info("SeedPanel", "onDetectEyeAuto received", { regions: regions.length });
      // REFUTE: do NOT stack eye-region seeds on top of a large suggestion set
      // (e.g. 125 MultiView seeds). `seed_grow` is a global geodesic Voronoi;
      // 125 + 4 seeds = ~128 tiny regions covering the whole mesh, which is
      // exactly the "碎成彩虹" failure in the user report. Eye regions are
      // semantic constraints for fusion / per-region commitment, not generic
      // watershed seeds, so we clear the advisory suggestion pool first.
      clearSuggestedSeeds();
      clearPlanarRegions();
      clearMultiviewRegions();
      setEyeRegions(regions);
    } catch {
      // error already surfaced via status message in detectEyeRegionsAuto
    } finally {
      setDetectingEye(false);
    }
  };

  // Layer 4 (docs/09): fuse Layer 1 planar + Layer 3 MultiView region
  // *membership* into one partition via edge-level majority vote, then commit
  // it — the fix for "the algorithms sketch useful regions but the real
  // partition is still just seeds". The backend runs both detectors with the
  // panel defaults and fuses their face sets; only cutThreshold is exposed
  // (1 = a cut must outvote keep; ties merge to suppress over-splitting).
  const readFuseDetails = () => fuseDetails.current;
  const onFuse = async () => {
    fuseOwner.current = captureTabOwnership();
    fuseDetails.current = null;
    setFusing(true);
    log.info("SeedPanel", "onFuse click", {
      eyeRegions: eyeRegions.length,
    });
    try {
      // Reserve this click before a later reset. Earlier strokes can
      // split eye regions, so read the protected faces at execution.
      await queueHistoryAction(async () => {
        if (!fuseOwner.current || !isCurrentTabOwnership(fuseOwner.current)) return;
        const eyeSets = useAppStore.getState().eyeRegions.map((r) => r.faceIndices);
        const result = await fuseSegmentation(2, 0, dihedralDeg, eyeSets);
        if (!isCurrentTabResult(result)) return;
        log.info("SeedPanel", "onFuse done", {
          segments: result.segments.length,
          eyeChannels: eyeSets.length,
        });
        const fuseLast = readFuseDetails();
        if (fuseLast) {
          const c = fuseLast.channels || {};
          const ec = fuseLast.edgeTotal ?? 0;
          const cut = fuseLast.edgeCut ?? 0;
          const min = fuseLast.regionSizeMin ?? 0;
          const med = fuseLast.regionSizeMedian ?? 0;
          const mx = fuseLast.regionSizeMax ?? 0;
          setStatusMessage(
            t("seed.fuseDetail", result.segments.length, c.planar ?? 0, c.multiview ?? 0, c.dihedral ?? 0, c.eye ?? 0, cut, ec, min, med, mx),
          );
        }
      });
    } catch {
      // error already surfaced via status message in fuseSegmentation
    } finally {
      fuseOwner.current = null;
      setFusing(false);
    }
  };

  // "Clear everything" — 后端 reset_segmentation 清空分区/涂装/history（不可撤销），
  // 前端顺手清掉算法 regions + 种子。Issue #28: the guard is the in-app
  // ResetConfirmDialog driven by utils/resetGate — window.confirm resolves
  // async in the Tauri WebView, so the old sync guard never bailed and the
  // wipe ran unasked. The button only OPENS the dialog; onResetAll runs
  // solely from the dialog's danger click, once, per the phase machine.
  const openResetConfirm = () => {
    setResetPhase((p) => resetGateTransition(p, "request"));
  };

  const onResetAll = async () => {
    const owner = captureTabOwnership();
    setResetPhase((p) => resetGateTransition(p, "confirm"));
    log.info("SeedPanel", "onResetAll confirmed");
    try {
      const applied = await resetSegmentation();
      if (!applied || !isCurrentTabOwnership(owner)) return;
      setStatusMessage(t("seed.resetAllDone"));
    } catch {
      // status already surfaced via useTauriCommand
    } finally {
      setResetPhase((p) => resetGateTransition(p, "settled"));
    }
  };

  const onGrow = async () => {
    const owner = captureTabOwnership();
    setGrowing(true);
    try {
      await queueHistoryAction(async () => {
        if (isCurrentTabOwnership(owner)) await runGrow();
      });
    } catch (e) {
      if (!isCurrentTabOwnership(owner)) return;
      const msg = e instanceof Error ? e.message : String(e);
      log.error("SeedPanel", "seedGrow failed", { error: msg });
      setStatusMessage(t("seed.growFailedPanel", msg));
    } finally {
      setGrowing(false);
    }
  };

  const runGrow = async () => {
    const {seedPoints, suggestedSeeds, eyeRegions, meshData} = useAppStore.getState();
    log.info("SeedPanel", "onGrow click", {
      seedPoints: seedPoints.length,
      suggested: suggestedSeeds.length,
      eyeRegions: eyeRegions.length,
      barrierDeg,
      optimizer,
    });
    // Retain suggestions alongside manual seeds. Reserve each detected
    // eye with one interior seed so neighbouring regions cannot absorb it.
    const eyeSeeds: SeedPoint[] = eyeRegions
      .map((r): SeedPoint | null => {
        if (!r.faceIndices.length) return null;
        // Median face inside the region. Not strictly a centroid but always
        // interior for a connected EyeRegion (the only kind the detector
        // emits), which is enough to anchor Dijkstra without falling on a
        // boundary edge.
        const f = r.faceIndices[Math.floor(r.faceIndices.length / 2)];
        return faceSeed(meshData, f);
      })
      .filter((s): s is SeedPoint => s !== null);

    // Eye seeds are semantic "reservations", not generic watershed seeds. If
    // they are the ONLY seeds, seed_grow would assign every face in the mesh to
    // the nearest eye centre (wrong: body/limbs become eye labels). Only let
    // them join the pool when there are real body seeds (manual or suggested)
    // to grow from; otherwise nudge the user toward the correct tool.
    const hasBodySeeds = seedPoints.length > 0 || suggestedSeeds.length > 0;
    if (eyeSeeds.length > 0 && !hasBodySeeds) {
      setStatusMessage(t("seed.eyeNeedBodySeeds"));
      return;
    }

    const seeds = [...seedPoints, ...suggestedSeeds, ...eyeSeeds];
    if (seeds.length === 0) {
      setStatusMessage(t("seed.needOne"));
      return;
    }
    setStatusMessage(
      t("seed.growPrep", seeds.length, seedPoints.length, suggestedSeeds.length, eyeSeeds.length, barrierDeg, String(optimizer)),
    );
    const result = await seedGrow(seeds, barrierDeg, optimizer);
    if (!isCurrentTabResult(result)) return;
    log.info("SeedPanel", "onGrow done", {
      segments: result.segments.length,
      movedFaces: result.segmentLabels.length,
    });
    setStatusMessage(t("seed.done", result.segments.length));
  };

  // The body of the hint switches based on whichever view / overlay / sub-mode
  // is currently relevant. Iteration 78: pick mode now owns its own line in
  // the priority list — the user has to see that "clicking now picks" BEFORE
  // they would otherwise read "clicking now places a seed".
  const hint = (() => {
    if (showEyeDetect && seedPickMode) return t("seed.eyePickHint");
    if (seedEraseMode) return t("seed.eraseHint");
    if (eyeRegions.length > 0) return t("seed.eyeHint");
    if (showCrossSectionDetect && crossSectionRegions.length > 0)
      return t("seed.crossSectionHint");
    if (showMultiviewDetect && multiviewRegions.length > 0)
      return t("seed.multiviewHint");
    if (showPlanarDetect && planarRegions.length > 0) return t("seed.planarHint");
    if (suggestedSeeds.length > 0) return t("seed.suggestHint");
    return t("seed.hint");
  })();

  return (
    <div
      className="seed-editor"
      ref={dock.panel}
      onKeyDown={event => {
        if (event.key === "Escape" && resetPhase === "idle" && !event.nativeEvent.isComposing && !event.defaultPrevented) {
          event.preventDefault();
          event.stopPropagation();
          closePanel();
        }
      }}
    >
      <div
        className="seed-editor__handle"
        {...dock.handle}
        title={t("seed.pickPanelTitle")}
      >
        <span style={styles.title}><WorkspaceIcon name="seed" /> {t("toolName.seed")}</span>
        {dock.floating && <button
          onClick={dock.reset}
          className="seed-editor__dock"
          title={t("seed.panelResetTitle")}
          aria-label={t("seed.panelResetTitle")}
        >
          {t("seed.panelReset")}
        </button>}
        <button
          onClick={closePanel}
          className="seed-editor__close"
          title={t("seed.closeTitle")}
          aria-label={t("seed.closeTitle")}
        >
          <WorkspaceIcon name="close" size={16} />
        </button>
      </div>
      <div className="seed-editor__body" key={segmentMode}>

      {/* Iteration B: explicit two-technique switcher. `auto` = fuse (global
          edge-vote, one click, no seeds); `manual` = grow (geodesic watershed
          from seed points / suggested seeds). They SHARE the eye-region
          reservation but are otherwise disjoint: planar / multiview /
          cross-section detectors feed the manual seed pool, the dihedral slider
          feeds fuse only. */}
      <div style={styles.modeTabs}>
        <button
          onClick={() => setSegmentMode("auto")}
          style={{ ...styles.modeTab, ...(segmentMode === "auto" ? styles.modeTabActive : {}) }}
          title={t("seed.modeAutoTitle")}
        >
          {t("seed.modeAuto")}
        </button>
        <button
          onClick={() => setSegmentMode("manual")}
          style={{ ...styles.modeTab, ...(segmentMode === "manual" ? styles.modeTabActive : {}) }}
          title={t("seed.modeManualTitle")}
        >
          {t("seed.modeManual")}
        </button>
      </div>
      <div className="seed-editor__hint">
        {segmentMode === "auto" ? t("seed.modeAutoHint") : hint}
      </div>

      {segmentMode === "manual" && (
        <>
        <div style={styles.row}>
        <span style={styles.label}>{t("seed.count", seedPoints.length)}</span>
        <button
          onClick={onToggleErase}
          style={{
            ...styles.subMode,
            ...(seedEraseMode ? styles.subModeActiveErase : {}),
          }}
          title={t("seed.eraseHint")}
        >
          {t("seed.eraseMode")}
        </button>
        {showEyeDetect && (
          <button
            onClick={onTogglePick}
            style={{
              ...styles.subMode,
              ...(seedPickMode ? styles.subModeActivePick : {}),
            }}
            title={seedPickMode ? t("seed.pickModeActive") : t("seed.pickMode")}
          >
            {t("seed.pickMode")}
          </button>
        )}
      </div>

      <div style={styles.row}>
        <span style={styles.label}>{t("seed.suggestCount")}</span>
        <input
          type="range"
          min={2}
          max={40}
          value={suggestCount}
          onChange={(e) => setSuggestCount(Number(e.target.value))}
          style={{ flex: 1 }}
        />
        <span style={styles.val}>{suggestCount}</span>
      </div>

      {showWeightSliders && (
        <>
          <div style={styles.row}>
            <span style={styles.label} title={t("seed.weightCurvHint")}>
              {t("seed.weightCurv")}
            </span>
            <input
              type="range"
              min={0}
              max={2}
              step={0.1}
              value={curvWeight}
              onChange={(e) => setCurvWeight(Number(e.target.value))}
              style={{ flex: 1 }}
            />
            <span style={styles.val}>{curvWeight.toFixed(1)}</span>
          </div>
          <div style={styles.row}>
            <span style={styles.label} title={t("seed.weightConcHint")}>
              {t("seed.weightConc")}
            </span>
            <input
              type="range"
              min={0}
              max={2}
              step={0.1}
              value={concWeight}
              onChange={(e) => setConcWeight(Number(e.target.value))}
              style={{ flex: 1 }}
            />
            <span style={styles.val}>{concWeight.toFixed(1)}</span>
          </div>
        </>
      )}

      <div className="seed-editor__suggest">
        <button onClick={onRecommend} disabled={recommending} style={styles.grow}>
          {recommending ? "…" : t("seed.suggest")}
        </button>
        <button
          onClick={clearSuggestedSeeds}
          disabled={suggestedSeeds.length === 0}
          style={styles.clear}
        >
          {t("seed.clearSuggest", suggestedSeeds.length)}
        </button>
      </div>

      {showPlanarDetect && (
      <div style={styles.row}>
        <button onClick={onDetectPlanar} disabled={detecting} style={styles.grow}>
          {detecting ? "…" : t("seed.planar")}
        </button>
        <button
          onClick={togglePlanarRegionsVisible}
          disabled={planarRegions.length === 0}
          className="seed-visibility-toggle"
          style={{
            ...styles.toggle,
            background: planarRegionsVisible ? "var(--bg-active)" : "transparent",
            color: planarRegionsVisible ? "var(--text-1)" : "var(--text-3)",
          }}
          title={t(planarRegionsVisible ? "seed.hide" : "seed.show")}
        >
          <WorkspaceIcon name={planarRegionsVisible ? "eye" : "eyeOff"} size={14} /> {planarRegions.length}
        </button>
        <button
          onClick={clearPlanarRegions}
          disabled={planarRegions.length === 0}
          style={styles.clear}
          title={t("seed.clearPlanarTitle")}
        >
          ×
        </button>
      </div>
      )}

      {showMultiviewDetect && (
      <div style={styles.row}>
        <button onClick={onDetectMultiView} disabled={detecting} style={styles.grow}>
          {detecting ? "…" : t("seed.multiview")}
        </button>
        <button
          onClick={toggleMultiviewRegionsVisible}
          disabled={multiviewRegions.length === 0}
          className="seed-visibility-toggle"
          style={{
            ...styles.toggle,
            background: multiviewRegionsVisible ? "var(--bg-active)" : "transparent",
            color: multiviewRegionsVisible ? "var(--text-1)" : "var(--text-3)",
          }}
          title={t(multiviewRegionsVisible ? "seed.hide" : "seed.show")}
        >
          <WorkspaceIcon name={multiviewRegionsVisible ? "eye" : "eyeOff"} size={14} /> {multiviewRegions.length}
        </button>
        <button
          onClick={clearMultiviewRegions}
          disabled={multiviewRegions.length === 0}
          style={styles.clear}
          title={t("seed.clearMultiviewTitle")}
        >
          ×
        </button>
      </div>
      )}

      {showCrossSectionDetect && (
      <div style={styles.row}>
        <button onClick={onDetectCrossSection} disabled={detecting} style={styles.grow}>
          {detecting ? "…" : t("seed.crossSection")}
        </button>
        <button
          onClick={toggleCrossSectionRegionsVisible}
          disabled={crossSectionRegions.length === 0}
          className="seed-visibility-toggle"
          style={{
            ...styles.toggle,
            background: crossSectionRegionsVisible ? "var(--bg-active)" : "transparent",
            color: crossSectionRegionsVisible ? "var(--text-1)" : "var(--text-3)",
          }}
          title={t(crossSectionRegionsVisible ? "seed.hide" : "seed.show")}
        >
          <WorkspaceIcon name={crossSectionRegionsVisible ? "eye" : "eyeOff"} size={14} /> {crossSectionRegions.length}
        </button>
        <button
          onClick={clearCrossSectionRegions}
          disabled={crossSectionRegions.length === 0}
          style={styles.clear}
          title={t("seed.clearCrossSectionTitle")}
        >
          ×
        </button>
      </div>
      )}
        </>
      )}

      {showEyeDetect && (
      <>
      <div style={styles.row}>
        <button
          onClick={onDetectEyeAuto}
          disabled={detectingEye}
          style={{
            ...styles.grow,
            background: "var(--accent)",
          }}
          title={t("seed.eyeAutoTitle")}
        >
          {detectingEye ? "…" : t("seed.eyeAuto")}
        </button>
      </div>

      <div style={styles.row}>
        <button
          onClick={onDetectEye}
          disabled={detectingEye || selectedSegment === null}
          style={{
            ...styles.grow,
            // Visual cue that the button is unusable because nothing is selected
            opacity: selectedSegment === null ? 0.5 : 1,
          }}
          title={
            selectedSegment === null
              ? t("seed.eyeNeedSegmentShort")
              : t("seed.eyeTitle")
          }
        >
          {detectingEye ? "…" : t("seed.eye")}
        </button>
        <button
          onClick={toggleEyeRegionsVisible}
          disabled={eyeRegions.length === 0}
          className="seed-visibility-toggle"
          style={{
            ...styles.toggle,
            background: eyeRegionsVisible ? "var(--bg-active)" : "transparent",
            color: eyeRegionsVisible ? "var(--text-1)" : "var(--text-3)",
          }}
          title={t(eyeRegionsVisible ? "seed.hide" : "seed.show")}
        >
          <WorkspaceIcon name={eyeRegionsVisible ? "eye" : "eyeOff"} size={14} /> {eyeRegions.length}
        </button>
        <button
          onClick={clearEyeRegions}
          disabled={eyeRegions.length === 0}
          style={styles.clear}
          title={t("seed.eyeTitle")}
        >
          ×
        </button>
      </div>

      {/* Persistent red hint that explains why Eye detect is inert — the
          status-bar toast gets overwritten by other commands, but this is
          unmistakable. Iteration 78 also routes the user to the new Pick mode
          (when no segment is selected AND pick mode isn't already active),
          instead of forcing them to hunt for the SegmentsPanel row. */}
      {selectedSegment === null && eyeRegions.length === 0 && !seedPickMode && (
        <div
          style={{
            marginTop: 6,
            padding: "6px 10px",
            background: "var(--bg-elevated)",
            color: "var(--text-2)",
            border: "1px solid var(--border)",
            borderRadius: 6,
            fontSize: 12,
            lineHeight: 1.4,
          }}
        >
          {t("seed.eyeNeedSegmentHint")}
        </div>
      )}

      </>
      )}
      {(showEyeDetect || (segmentMode === "manual" && (showPlanarDetect || showMultiviewDetect || showCrossSectionDetect))) && (
        <div style={{ ...styles.row, flexWrap: "wrap" }}>
          <button onClick={() => setOnlyVisible(null)} style={styles.miniBtn}>{t("seed.showAll")}</button>
          {([
            ["planar", showPlanarDetect && segmentMode === "manual", planarRegions.length, "seed.soloPlanar"],
            ["multiview", showMultiviewDetect && segmentMode === "manual", multiviewRegions.length, "seed.soloMultiview"],
            ["crosssection", showCrossSectionDetect && segmentMode === "manual", crossSectionRegions.length, "seed.soloCrossSection"],
            ["eye", showEyeDetect, eyeRegions.length, "seed.soloEye"],
          ] as const).map(([channel, enabled, count, label]) => enabled && (
            <button key={channel} title={t(label)} onClick={() => setOnlyVisible(channel)} disabled={!count} style={styles.miniBtn}>{t(label)}</button>
          ))}
        </div>
      )}

      {segmentMode === "auto" && (
        <>
          {/* Geometry backbone for the fusion: dihedral crease angle. On smooth /
              single-colour meshes the planar + multiview channels have no signal,
              so this is what actually splits the model into parts. Lower = more,
              finer regions; higher = fewer, coarser parts. Floor is 0°: probed on
              godzilla (1.5M faces) 0° terminates in ~46s and returns 82 regions /
              largest 13.7% — no fragmentation explosion, just slightly finer than
              2°. Default 5° (was 2°): sane first-shot for hard-surface models;
              sculpted figures spread their part folds over sub-5° edges and still
              want 2-3° — the slider hint says so explicitly. */}
          <div style={styles.row}>
            <span style={styles.label} title={t("seed.fuseDihedralHint")}>
              {t("seed.fuseDihedral")}
            </span>
            <input
              type="range"
              min={0}
              max={35}
              value={dihedralDeg}
              onChange={(e) => setDihedralDeg(Number(e.target.value))}
              style={{ flex: 1 }}
            />
            <span style={styles.val}>{dihedralDeg}°</span>
          </div>

          {/* Layer 4 fusion — one click turns the algorithm regions into the
              actual partition, no seed placement required. */}
          <div style={styles.row}>
            <button onClick={onFuse} disabled={fusing} style={styles.fuse} title={t("seed.fuseTitle")}>
              {fusing ? "…" : t("seed.fuse")}
            </button>
          </div>
        </>
      )}


      {resetPhase !== "idle" && (
        <ResetConfirmDialog
          running={resetPhase === "running"}
          onCancel={() => setResetPhase((p) => resetGateTransition(p, "cancel"))}
          onConfirm={onResetAll}
        />
      )}

      {segmentMode === "manual" && (
        <>
          <div style={styles.row}>
            <span style={styles.label}>{t("seed.barrier")}</span>
            <input
              type="range"
              min={10}
              max={90}
              value={barrierDeg}
              onChange={(e) => setBarrierDeg(Number(e.target.value))}
              style={{ flex: 1 }}
            />
            <span style={styles.val}>{barrierDeg}°</span>
          </div>
          <div style={styles.row}>
            <span style={styles.label} title={t("seed.barrierHint")}>
              {t("seed.barrierHint")}
            </span>
          </div>

          <div style={styles.row}>
            <label style={{ ...styles.label, display: "flex", alignItems: "center", gap: 6 }}>
              <input
                type="checkbox"
                checked={optimizer}
                onChange={(e) => setOptimizer(e.target.checked)}
              />
              {t("seed.optimizer")}
            </label>
          </div>

          <div style={styles.buttonRow}>
            <button onClick={onGrow} disabled={growing} style={styles.grow}>
              {growing ? "…" : t("seed.grow")}
            </button>
            <button onClick={clearSeedPoints} disabled={seedPoints.length === 0} style={styles.clear}>
              {t("seed.clear")}
            </button>
          </div>
        </>
      )}
      {/* Reset partition — wipes meshData.segmentLabels + faceColors + history
          and clears every algorithm overlay. Indispensable since the previous
          "× buttons" only cleared their own data slice. The click opens the
          in-app confirm (#28); only the dialog's danger button resets. */}
      <div style={styles.resetRow}>
        <button
          onClick={openResetConfirm}
          disabled={resetPhase === "running"}
          style={styles.danger}
          title={t("seed.clearAllTitle")}
        >
          {resetPhase === "running" ? "…" : t("seed.clearAll")}
        </button>
      </div>
      </div>
    </div>
  );
}

const styles: Record<string, React.CSSProperties> = {
  title: { display: "flex", alignItems: "center", flex: 1, gap: 6, fontWeight: 700, fontSize: 13, marginBottom: 4 },
  modeTabs: {
    display: "flex",
    gap: 6,
    marginBottom: 4,
  },
  modeTab: {
    flex: 1,
    padding: "6px 8px",
    border: "1px solid var(--border, #555)",
    borderRadius: 6,
    background: "transparent",
    color: "var(--text-2)",
    cursor: "pointer",
    fontSize: 12,
    fontWeight: 600,
  },
  modeTabActive: {
    border: "1px solid var(--accent, #4a9eff)",
    background: "var(--accent)",
    color: "var(--on-accent)",
    boxShadow: "inset 0 0 0 1px var(--accent, #4a9eff)",
  },
  // Acceptance round 4 feedback #1: rows were packed tight (6px) — widen to
  // 10px so the panel breathes; mode tabs and the header keep their own
  // rhythm.
  row: { display: "flex", alignItems: "center", gap: 8, marginBottom: 10 },
  label: { flex: "0 1 auto", overflowWrap: "anywhere" },
  val: { flex: "0 0 auto", width: 32, textAlign: "right", color: "var(--text-2, #ccc)" },
  buttonRow: { display: "flex", gap: 8, marginTop: 10 },
  // The destructive reset row sits alone at the very bottom (both modes) —
  // give it clear separation from the primary action above it.
  resetRow: { display: "flex", marginTop: 12 },
  fuse: {
    flex: 1,
    padding: "8px 10px",
    borderRadius: 6,
    border: "1px solid var(--accent)",
    background: "var(--accent)",
    color: "var(--on-accent)",
    cursor: "pointer",
    fontSize: 13,
    fontWeight: 700,
  },
  danger: {
    flex: 1,
    padding: "6px 10px",
    borderRadius: 6,
    border: "1px solid var(--danger-border)",
    background: "transparent",
    color: "var(--danger-border)",
    cursor: "pointer",
    fontSize: 12,
    fontWeight: 600,
  },
  grow: {
    flex: 1,
    padding: "6px 10px",
    borderRadius: 6,
    border: "1px solid var(--accent, #4a9eff)",
    background: "var(--accent, #4a9eff)",
    color: "var(--on-accent)",
    cursor: "pointer",
    fontSize: 13,
  },
  clear: {
    padding: "6px 10px",
    borderRadius: 6,
    border: "1px solid var(--border, #555)",
    background: "transparent",
    color: "var(--text-2, #ccc)",
    cursor: "pointer",
    fontSize: 13,
  },
  toggle: {
    padding: "6px 8px",
    borderRadius: 6,
    border: "1px solid var(--border, #555)",
    cursor: "pointer",
    fontSize: 12,
    minWidth: 56,
    textAlign: "center",
  },
  miniBtn: {
    padding: "4px 8px",
    borderRadius: 4,
    border: "1px solid var(--border, #555)",
    background: "transparent",
    color: "var(--text-2, #ccc)",
    cursor: "pointer",
    fontSize: 12,
    flex: 1,
  },
  // Sub-mode buttons (Place / Erase / Pick). When inactive they look like the
  // other secondary buttons; when active the colour signals which sub-mode is
  // armed so a single glance tells the user what the next mesh click will do.
  subMode: {
    flex: 1,
    padding: "5px 8px",
    borderRadius: 6,
    border: "1px solid var(--border, #555)",
    background: "transparent",
    color: "var(--text-2, #ccc)",
    cursor: "pointer",
    fontSize: 11,
    fontWeight: 500,
  },
  subModeActiveErase: {
    border: "1px solid var(--danger-border)",
    color: "var(--danger-border)",
    background: "var(--bg-active)",
  },
  subModeActivePick: {
    border: "1px solid var(--accent-text)",
    color: "var(--accent-text)",
    background: "var(--bg-active)",
  },
};
