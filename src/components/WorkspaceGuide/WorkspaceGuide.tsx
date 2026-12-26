import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useAppStore } from "../../store/appStore";
import { PaintTool } from "../../types/mesh";
import { WorkspaceIcon } from "../WorkspaceIcon";
import { guideCopy, icons, steps, type GuideStep } from "./guideCopy";
import { GuidePreview } from "./GuidePreview";
import { useGuideOccupied } from "./useGuideOccupied";
import "./workspaceGuide.css";

const TOUR = "workspace-tour";
const tipId = (step: GuideStep) => `workspace-tip-${step}`;
const idleDelay = 10_000;
const gapBetweenTips = 60_000;
const readingTime = 20_000;

type Store = ReturnType<typeof useAppStore.getState>;
function relevantTip(s: Store): GuideStep | null {
  const mesh = s.meshData;
  if (!s.isLoaded || !mesh?.faceCount || s.activeTabId == null) return null;
  if (mesh.texturePainting || mesh.hasProjectionPaint) return "projection";
  if (s.segments.length) return s.activeTool === PaintTool.Fill ? "fill" : "smart";
  if (s.activeTool === PaintTool.View && !s.canUndo && !s.canRedo && mesh.engineeringState !== "restored") return "partition";
  return null;
}

type GuideProps = { blocked: boolean; replayKey: number; onLocateProjection?: () => void };

export function WorkspaceGuide({ blocked, replayKey, onLocateProjection }: GuideProps) {
  const enabled = useAppStore(s => s.guideEnabled);
  const seen = useAppStore(s => s.guideSeen);
  const plate = useAppStore(s => s.activeTabId);
  const epoch = useAppStore(s => s.tabEpoch);
  const busy = useAppStore(s => s.isLoading || s.importBusy || s.saveBusy || !!s.pendingImportPath ||
    s.pendingCloseTabId != null || !!s.importError || s.debugLogOpen);
  const editingRegions = useAppStore(s => !!s.undoLassoPoint ||
    [PaintTool.Seed, PaintTool.Lasso, PaintTool.Segment].includes(s.activeTool));
  const candidate = useAppStore(relevantTip);
  const [firstRun, setFirstRun] = useState(() => enabled && !seen.includes(TOUR));
  const [finishedReplay, setFinishedReplay] = useState(0);
  const manual = replayKey > finishedReplay;
  const tour = manual || (enabled && firstRun);
  const waitingForWorkspace = !blocked && !busy && (!editingRegions || manual);
  const occupied = useGuideOccupied(waitingForWorkspace && (tour || (enabled && !!candidate)));
  const available = waitingForWorkspace && !occupied;
  const tipsAllowedAfter = useRef(0);
  useEffect(() => { if (!enabled) setFirstRun(false); }, [enabled]);
  const closeTour = useCallback(() => {
    setFirstRun(false);
    setFinishedReplay(replayKey);
    tipsAllowedAfter.current = Date.now() + idleDelay;
  }, [replayKey]);
  const onTip = useCallback(() => { tipsAllowedAfter.current = Date.now() + gapBetweenTips; }, []);

  if (tour) return <Tour key={replayKey} available={available} epoch={epoch} manual={manual}
    onLocateProjection={onLocateProjection} onClose={closeTour} />;
  if (!enabled || !available || !candidate) return null;
  // Remounting cancels the old timer even if the two plates need the same tip.
  return <ContextTip key={`${plate}:${epoch}:${candidate}`} step={candidate}
    seen={seen.includes(tipId(candidate))} nextAt={tipsAllowedAfter.current} onShow={onTip} />;
}

type TourProps = {
  available: boolean; epoch: number; manual: boolean; onClose: () => void; onLocateProjection?: () => void;
};

function Tour({ available, epoch, manual, onClose, onLocateProjection }: TourProps) {
  const language = useAppStore(s => s.language);
  const markSeen = useAppStore(s => s.markGuideSeen);
  const loaded = useAppStore(s => s.isLoaded);
  const hasRegions = useAppStore(s => s.segments.length > 0);
  const drafting = useAppStore(s => !!s.undoLassoPoint || s.activeTool === PaintTool.Seed);
  const [index, setIndex] = useState(0);
  const [partitionVisible, setPartitionVisible] = useState(false);
  const owner = useRef(loaded ? epoch : null);
  const plateChanged = owner.current !== null && owner.current !== epoch;
  const previousRegions = useRef(hasRegions);
  const next = useRef<HTMLButtonElement>(null);
  const opener = useRef<Element | null>(null);
  const step = steps[index];
  const copy = guideCopy[language];
  const chooseTool = step === "partition" && hasRegions && !drafting;
  const showPartition = step === "partition" && !hasRegions && partitionVisible;
  const lesson = chooseTool ? copy.ready : showPartition ? copy.imported : copy.steps[step];
  useLayoutEffect(() => {
    if (plateChanged) {
      onClose();
      return;
    }
    if (loaded && owner.current === null) {
      owner.current = epoch;
      setIndex(0);
    }
    if (hasRegions && !previousRegions.current) setIndex(0);
    previousRegions.current = hasRegions;
    if (available) {
      setPartitionVisible(!!document.querySelector(".region-start button:enabled"));
      if (manual && !opener.current) {
        opener.current = document.activeElement;
        next.current?.focus({ preventScroll: true });
      }
    }
  }, [available, epoch, loaded, hasRegions, manual, onClose, plateChanged]);
  useEffect(() => {
    if (available && !plateChanged) markSeen(TOUR);
  }, [available, markSeen, plateChanged]);

  function dismiss() {
    onClose();
    if (opener.current instanceof HTMLElement && opener.current.isConnected) opener.current.focus({ preventScroll: true });
  }

  function activateTool(target: "smart" | "fill") {
    const state = useAppStore.getState();
    state.dismissSegmentViewHint();
    state.setActiveTool(target === "smart" ? PaintTool.SmartBrush : PaintTool.Fill);
    setIndex(steps.indexOf(target));
    next.current?.focus({ preventScroll: true });
  }

  if (!available || plateChanged) return null;
  return (
    <section className="workspace-guide workspace-guide--tour" aria-label={copy.tour}
      data-locate={showPartition ? "partition" : undefined}
      onKeyDown={event => {
        if (event.key !== "Escape" || event.nativeEvent.isComposing) return;
        event.stopPropagation();
        dismiss();
      }}>
      <header className="workspace-guide__heading"><span>{copy.tour}</span><span>{index + 1} / {steps.length}</span></header>
      <div className="workspace-guide__lesson" aria-live="polite">
        <GuidePreview key={step} step={step} />
        <h2>{lesson.title}</h2>
        <p>{lesson.text}</p>
      </div>
      {chooseTool && <div className="workspace-guide__choices">
        <button type="button" onClick={() => activateTool("smart")}>{copy.refine}</button>
        <button type="button" onClick={() => activateTool("fill")}>{copy.paint}</button>
      </div>}
      <div className="workspace-guide__steps">
        {steps.map((id, position) =>
          <button key={id} type="button" aria-current={position === index ? "step" : undefined}
            onClick={() => setIndex(position)}>
            <WorkspaceIcon name={icons[id]} size={15} />{copy.steps[id].label}
          </button>)}
      </div>
      <footer>
        <button type="button" onClick={dismiss}>{copy.skip}</button>
        {step === "projection" && onLocateProjection &&
          <button type="button" className="workspace-guide__locate" onClick={onLocateProjection}>{copy.locate}</button>}
        <button type="button" className="workspace-guide__primary" ref={next}
          onClick={() => index === steps.length - 1 ? dismiss() : setIndex(index + 1)}>
          {index === steps.length - 1 ? copy.done : copy.next}
        </button>
      </footer>
    </section>
  );
}

function ContextTip({ step, seen, nextAt, onShow }: { step: GuideStep; seen: boolean; nextAt: number; onShow: () => void }) {
  const copy = guideCopy[useAppStore(s => s.language)];
  const markSeen = useAppStore(s => s.markGuideSeen);
  const setEnabled = useAppStore(s => s.setGuideEnabled);
  const [visible, setVisible] = useState(false);
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  useEffect(() => {
    if (seen) return;
    const timer = window.setTimeout(() => {
      // PartitionEntry owns blank-mesh detection, including imported vertex colours.
      if (step === "partition" && !document.querySelector(".region-start button:enabled")) return;
      onShow();
      setVisible(true);
      markSeen(tipId(step));
    }, Math.max(idleDelay, nextAt - Date.now()));
    return () => window.clearTimeout(timer);
  }, [step, seen, nextAt, onShow, markSeen]);
  useEffect(() => {
    if (!visible || hover || focus) return;
    const timer = window.setTimeout(() => setVisible(false), readingTime);
    return () => window.clearTimeout(timer);
  }, [visible, hover, focus]);
  if (!visible) return null;
  return (
    <section className="workspace-guide workspace-guide--tip" aria-label={copy.tip}
      onPointerEnter={() => setHover(true)} onPointerLeave={() => setHover(false)}
      onFocus={() => setFocus(true)} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setFocus(false); }}
      onKeyDown={event => { event.stopPropagation(); if (event.key === "Escape") setVisible(false); }}>
      <header className="workspace-guide__heading"><span><WorkspaceIcon name={icons[step]} />{copy.tip}</span>
        <button type="button" aria-label={copy.dismiss} title={copy.dismiss} onClick={() => setVisible(false)}>×</button>
      </header>
      <p>{copy.tips[step]}</p>
      <footer><button type="button" onClick={() => setEnabled(false)}>{copy.disable}</button></footer>
    </section>
  );
}
