import { selectRegion } from "../../store/regionSelection";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useAppStore } from "../../store/appStore";
import { useTauriCommand } from "../../hooks/useTauriCommand";
import { queueHistoryAction } from "../../hooks/useHistory";
import { useSegmentMerge } from "../../hooks/useSegmentMerge";
import { useT } from "../../i18n";
import { segmentColorHex } from "../../utils/segmentPalette";
import { MANUAL_SEGMENT_OFFSET } from "../../hooks/usePaintTool";
import { displaySegmentName, isDefaultSegmentName } from "../../utils/segmentLabel";
import { toggleHiddenLabels, isolateLabel, pruneHiddenLabels } from "../../utils/segmentVisibility";
import { captureTabOwnership, isCurrentTabOwnership } from "../../utils/tabCommand";
import { listenViewportKeydown } from "../../utils/viewportKeyboard";
import { shortcutLabel } from "../../utils/shortcuts";
import { ALGORITHM_KINDS, buildAlgorithm, DEFAULT_ALGORITHM_PARAMS, type AlgorithmKind } from "../../types/segment";
import type { Segment } from "../../types/mesh";
import { WorkspaceIcon } from "../WorkspaceIcon";
import { RegionPreview, type PreviewRequest } from "./RegionPreview";
import { useRegionCopy } from "./regionCopy";
import "./regions.css";

export function SegmentsPanel() {
  const epoch = useAppStore(s => s.tabEpoch);
  return <RegionInspector key={epoch} />;
}

// Model hover changes at pointer speed. Update only the two affected rows.
function useRegionList(rows: Segment[], hidden: Set<number>) {
  const list = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const root = list.current;
    if (!root) return;
    let previous: Element | null = null;
    function mark(id: number | null) {
      previous?.removeAttribute("data-hovered");
      previous = id == null || hidden.has(id) ? null : root!.querySelector(`[data-region="${id}"]`);
      previous?.setAttribute("data-hovered", "true");
    }
    mark(useAppStore.getState().hoveredSegment);
    const unsubscribe = useAppStore.subscribe((now, last) => {
      if (now.hoveredSegment !== last.hoveredSegment) mark(now.hoveredSegment);
    });
    return () => { unsubscribe(); previous?.removeAttribute("data-hovered"); };
  }, [rows, hidden]);
  return list;
}

function RegionInspector() {
  const t = useT();
  const copy = useRegionCopy();
  const segments = useAppStore(s => s.segments);
  const zh = useAppStore(s => s.language === "zh");
  const [searching, setSearching] = useState(false);
  const [query, setQuery] = useState("");
  const [order, setOrder] = useState("id");
  const searchLabel = zh ? "查找分区" : "Find regions";
  function closeSearch() {
    setSearching(false);
    setQuery("");
    setOrder("id");
  }
  const visibleRows = useMemo(() => {
    const term = query.trim().toLowerCase();
    const rows = segments.filter(seg => {
      const number = seg.id >= MANUAL_SEGMENT_OFFSET ? seg.id - MANUAL_SEGMENT_OFFSET + 1 : seg.id + 1;
      return !term || displaySegmentName(seg.name, t).toLowerCase().includes(term) || String(number) === term.replace(/^#/, "");
    });
    if (order === "faces") rows.sort((a,b) => b.faceCount - a.faceCount || a.id-b.id);
    if (order === "name") {
      const collator = new Intl.Collator(zh ? "zh" : "en", { numeric: true });
      rows.sort((a,b) => collator.compare(displaySegmentName(a.name,t),displaySegmentName(b.name,t)));
    }
    return rows;
  }, [segments, query, order, zh, t]);
  const mesh = useAppStore(s => s.meshData);
  const segmentView = useAppStore(s => s.segmentView);
  const version = useAppStore(s => s.historyVersion);
  const [surfaces, setSurfaces] = useState(new Map<number,number>());
  useEffect(() => {
    if (segmentView || !mesh || !segments.length) return;
    const {segmentLabels: labels, faceColors: rgba} = mesh;
    if (!labels || !rgba) return;
    let i = 0, mixed = 0;
    const result = new Map<number,number>();
    const scan = () => {
      const end = Math.min(i+50000,labels.length);
      for (; i < end; i++) {
        const id = labels[i], offset = 4*i;
        const color = rgba[offset]*65536 + rgba[offset+1]*256 + rgba[offset+2];
        const old = result.get(id);
        if (old === undefined) result.set(id,color);
        else if (old !== color && old !== -1) {
          result.set(id,-1);
          if (++mixed === segments.length) break;
        }
      }
      if (mixed < segments.length && i < labels.length) timer = window.setTimeout(scan, 0);
      else setSurfaces(result);
    };
    let timer = window.setTimeout(scan, 80);
    return () => window.clearTimeout(timer);
  }, [mesh, segmentView, version, segments]);
  const swatch = (id:number) => {
    const color = surfaces.get(id);
    const mixed = !segmentView && color === -1;
    const background = segmentView ? segmentColorHex(id) : color == null ? "var(--control-face)" :
      mixed ? "linear-gradient(135deg,#6891aa 48%,#edc99e 52%)" : "#" + color.toString(16).padStart(6,"0");
    const title = segmentView ? copy.region : mixed ? (zh ? "多种表面色" : "Multiple surface colours") : copy.surface + (color == null ? "" : " · "+background.toUpperCase());
    return <i className="region-dot" data-surface={!segmentView} style={{background}} title={title}/>;
  };
  const selected = useAppStore(s => s.selectedSegment);
  const hidden = useAppStore(s => s.hiddenSegments);
  const list = useRegionList(visibleRows, hidden);
  const isLoaded = useAppStore(s => s.isLoaded);
  const busy = useAppStore(s => s.isLoading || s.importBusy || s.saveBusy);
  const { picked, merging, mergePicked } = useSegmentMerge();
  const pickedSet = useMemo(() => new Set(picked), [picked]);
  const { renameSegment, splitSegment, resegmentRegion } = useTauriCommand();
  const [editing, setEditing] = useState<number | null>(null);
  const [draft, setDraft] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const closing = useRef(false);
  const [angle, setAngle] = useState(30);
  const [recutFor, setRecutFor] = useState<number | null>(null);
  const [kind, setKind] = useState<AlgorithmKind>("concavity");
  const [targetCount, setTargetCount] = useState(6);
  const [working, setWorking] = useState(false);
  const [preview, setPreview] = useState<(PreviewRequest & {mesh: typeof mesh; version: number}) | null>(null);
  const openPreview = (request: PreviewRequest) => setPreview({ ...request, mesh, version });
  useEffect(() => { setPreview(null); }, [mesh,version,selected,busy]);
  const single = picked.length < 2 && selected !== null && !hidden.has(selected)
    ? segments.find(s => s.id === selected) : undefined;
  const anchor = picked.length > 1 ? segments.find(s => s.id === picked[0]) : undefined;
  const disabled = busy || working || merging;

  useLayoutEffect(() => {
    const id = editing ?? picked[picked.length - 1] ?? selected;
    const root = list.current;
    const row = root?.querySelector<HTMLElement>(`[data-region="${id}"]`);
    if (!row || !root) return;
    const bounds = root.getBoundingClientRect(), box = row.getBoundingClientRect();
    if (box.bottom > bounds.bottom) root.scrollTop += box.bottom - bounds.bottom;
    else if (box.top < bounds.top) root.scrollTop += box.top - bounds.top;
  }, [list, selected, editing, picked, recutFor]);

  useEffect(() => {
    if (editing !== null) {
      input.current?.focus();
      input.current?.select();
    }
  }, [editing]);

  useEffect(() => {
    const state = useAppStore.getState();
    const live = new Set(segments.map(s => s.id));
    const nextHidden = pruneHiddenLabels(state.hiddenSegments, live);
    if (nextHidden.size !== state.hiddenSegments.size) state.setHiddenSegments(nextHidden);
    const nextPicked = state.mergePicked.filter(id => live.has(id));
    if (nextPicked.length !== state.mergePicked.length) {
      const anchor = nextPicked[0];
      useAppStore.setState({ mergePicked: nextPicked, selectedSegment: anchor != null && !nextHidden.has(anchor) ? anchor : null });
    }
    const nextViewSelection = state.viewSelectedRegions.filter(id => live.has(id));
    if (nextViewSelection.length !== state.viewSelectedRegions.length) state.setViewSelectedRegions(nextViewSelection);
    if (state.inspectorHover !== null && !live.has(state.inspectorHover)) useAppStore.setState({ inspectorHover: null });
    if (!nextPicked.length && state.selectedSegment !== null && !live.has(state.selectedSegment)) state.setSelectedSegment(null);
  }, [segments]);
  useEffect(() => () => { useAppStore.setState({ inspectorHover: null }); }, []);
  useEffect(() => {
    if (selected !== editing) setEditing(null);
    if (selected !== recutFor || picked.length > 1) setRecutFor(null);
  }, [selected, editing, recutFor, picked.length]);
  useEffect(() => listenViewportKeydown(e => {
    if (e.key !== "Escape") return;
    const state = useAppStore.getState();
    if (state.activeTool === "lasso" && state.undoLassoPoint) return;
    if (!state.mergePicked.length && !state.viewSelectedRegions.length && state.selectedSegment === null) return;
    useAppStore.setState({ mergePicked: [], selectedSegment: null, viewSelectedRegions: [] });
    state.setStatusMessage(t("segments.selectionCleared"));
  }), [t]);

  function pick(id: number, additive: boolean) {
    selectRegion(id, additive ? "additive" : "row");
  }

  function visibility(next: Set<number>) {
    const state = useAppStore.getState();
    state.setHiddenSegments(next);
    if (state.selectedSegment !== null && next.has(state.selectedSegment)) state.setSelectedSegment(null);
    if (state.inspectorHover !== null && next.has(state.inspectorHover)) useAppStore.setState({ inspectorHover: null });
  }

  function isolate(id: number) {
    visibility(isolateLabel(segments.map(s => s.id), id));
    useAppStore.getState().setStatusMessage(t("segments.isolateDone", id));
  }

  function beginEdit(region: Segment) {
    useAppStore.setState({ selectedSegment: region.id, mergePicked: [region.id], viewSelectedRegions: [] });
    closing.current = false;
    setDraft(displaySegmentName(region.name, t));
    setEditing(region.id);
  }

  function finishEdit(region: Segment, save: boolean) {
    if (closing.current) return;
    closing.current = true;
    setEditing(null);
    // Leaving an untouched default name keeps it translatable after a language switch.
    if (save && draft !== displaySegmentName(region.name, t)) void renameSegment(region.id, draft);
  }

  async function split(id: number) {
    if (disabled) return;
    const owner = captureTabOwnership();
    setWorking(true);
    try {
      await queueHistoryAction(async () => {
        const live = useAppStore.getState();
        if (!isCurrentTabOwnership(owner) || live.isLoading || live.importBusy || live.saveBusy || !live.segments.some(s => s.id === id)) return;
        const result = await splitSegment(id, { type: "crease", thresholdDeg: angle });
        if (!result || !isCurrentTabOwnership(owner)) return;
        const state = useAppStore.getState();
        state.setStatusMessage(t("segments.splitDone", result.movedFaces));
        if (state.selectedSegment === id || state.selectedSegment === null) {
          useAppStore.setState({ selectedSegment: result.keptLabel, mergePicked: [result.keptLabel] });
        }
      });
    } finally {
      setWorking(false);
    }
  }

  function recutParameters() {
    const algorithm = buildAlgorithm(kind, DEFAULT_ALGORITHM_PARAMS);
    if (algorithm.type === "dihedral") algorithm.angleThreshold = targetCount;
    else if (algorithm.type === "fhGraph") algorithm.scale = targetCount / 10;
    else if ("maxHulls" in algorithm) algorithm.maxHulls = targetCount;
    else algorithm.k = targetCount;
    return algorithm;
  }

  async function recut(id: number) {
    if (disabled) return;
    const owner = captureTabOwnership();
    const algorithm = recutParameters();
    setWorking(true);
    try {
      await queueHistoryAction(async () => {
        const live = useAppStore.getState();
        if (!isCurrentTabOwnership(owner) || live.isLoading || live.importBusy || live.saveBusy || !live.segments.some(s => s.id === id)) return;
        // Rust lends the mesh to the segmentation worker until the result returns.
        useAppStore.setState({ isLoading: true, loadingKind: "segment", segmentStage: "recut", segmentProgress: 0 });
        try {
          const result = await resegmentRegion(id, algorithm);
          if (!isCurrentTabOwnership(owner)) return;
          const state = useAppStore.getState();
          state.setStatusMessage(t("segments.resegmentDone", result.segments.length));
          if (state.selectedSegment === id) useAppStore.setState({ selectedSegment: null, mergePicked: [] });
          setRecutFor(null);
        } catch {
          // The command reports its localised error. Retain parameters for retry.
        } finally {
          if (isCurrentTabOwnership(owner)) useAppStore.getState().setLoading(false);
        }
      });
    } finally {
      setWorking(false);
    }
  }

  function toggleAll() {
    visibility(hidden.size ? new Set() : new Set(segments.map(s => s.id)));
  }

  if (!isLoaded && !segments.length) {
    return <section className="region-intro" aria-label={t("segments.title")}>
      <WorkspaceIcon name="geometry" size={32}/>
      <h2>{zh ? "按分区上色" : "Colour by region"}</h2>
      <p>{zh ? <>在这里选中分区，<br/>隐藏、合并或继续细分。</> : "Select regions here to hide, merge or split them."}</p>
      <span>{copy.import} <kbd>{shortcutLabel("import")}</kbd></span>
    </section>;
  }

  return (
    <section className="region-inspector" aria-label={t("segments.title")}>
      <header className="region-heading">
        <h2>{t("workspace.regionCount", segments.length)}</h2>
        {!!hidden.size && <small>{t("segments.hiddenCount", hidden.size)}</small>}
        {!!segments.length && <button title={t("segments.toggleAll")} onClick={toggleAll}>{t(hidden.size ? "segments.showAll" : "segments.hideAll")}</button>}
        {!!segments.length && <button className="find-region" title={searchLabel} aria-label={searchLabel} aria-expanded={searching}
          onClick={() => searching ? closeSearch() : setSearching(true)}><WorkspaceIcon name={searching ? "close" : "search"} size={15}/></button>}
      </header>
      {searching && !!segments.length && <div className="region-search" onKeyDown={e => {
        if (e.key === "Escape" && !e.nativeEvent.isComposing) {
          e.preventDefault(); e.stopPropagation();
          e.currentTarget.parentElement?.querySelector<HTMLButtonElement>(".find-region")?.focus();
          closeSearch();
        }
      }}>
        <input type="search" autoFocus aria-label={searchLabel} placeholder={zh ? "名称或编号" : "Name or number"} value={query} onChange={e => setQuery(e.target.value)}/>
        <select aria-label={zh ? "排序" : "Sort by"} value={order} onChange={e => setOrder(e.target.value)}>
          <option value="id">{zh ? "编号" : "Number"}</option><option value="faces">{zh ? "面数" : "Faces"}</option><option value="name">{zh ? "名称" : "Name"}</option>
        </select>
      </div>}
      {!segments.length ? <p className="region-empty">{t(isLoaded ? "segments.emptyLoaded" : "segments.empty")}</p> : (
        <div className="region-list" ref={list} aria-label={t("segments.title")} onMouseLeave={() => useAppStore.setState({ inspectorHover: null })}>
          {!visibleRows.length && <p role="status" className="region-empty">{zh ? "没有匹配的分区" : "No matching regions"}</p>}
          {visibleRows.map(seg => {
            const isHidden = hidden.has(seg.id);
            const isPicked = pickedSet.has(seg.id) || selected === seg.id;
            const name = displaySegmentName(seg.name, t);
            return (
              <div className="region-row" data-selected={isPicked} data-hidden={isHidden} data-region={seg.id} key={seg.id}
                onMouseEnter={() => useAppStore.setState({ inspectorHover: isHidden ? null : seg.id })}>
                {editing === seg.id ? (
                  <input className="region-name-edit" ref={input} aria-label={copy.rename} value={draft} maxLength={64}
                    onChange={e => setDraft(e.target.value)} onBlur={() => finishEdit(seg, true)}
                    onKeyDown={e => {
                      e.stopPropagation();
                      if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                      if (e.key === "Enter" || e.key === "Escape") { e.preventDefault(); finishEdit(seg, e.key === "Enter"); }
                    }} />
                ) : (
                  <button className="region-pick" aria-pressed={isPicked} title={name + " · ID " + seg.id + "\n" + t("segments.renameHint")}
                    onClick={e => pick(seg.id, e.ctrlKey || e.metaKey)} onDoubleClick={() => beginEdit(seg)}>
                    {swatch(seg.id)}
                    {!isDefaultSegmentName(seg.name) && <span className="region-id">#{seg.id >= MANUAL_SEGMENT_OFFSET ? seg.id - MANUAL_SEGMENT_OFFSET + 1 : seg.id + 1}</span>}
                    <span className="region-name" title={name}>{name}</span>
                    <small className="region-faces">{seg.faceCount.toLocaleString()} {copy.faces}</small>
                  </button>
                )}
                <button className="region-eye" title={t("segments.eyeHint")} aria-label={t("segments.eyeHint") + " · " + name}
                  aria-pressed={!isHidden} onClick={e => e.altKey ? isolate(seg.id) : visibility(toggleHiddenLabels(hidden, pickedSet.has(seg.id) ? picked : [seg.id]))}>
                  <WorkspaceIcon name={isHidden ? "eyeOff" : "eye"} />
                </button>
              </div>
            );
          })}
        </div>
      )}
      {single && <section className="region-operations" aria-label={copy.selected}>
        <h3 title={"ID " + single.id}>{swatch(single.id)}<span className="region-name" title={displaySegmentName(single.name, t)}>{displaySegmentName(single.name, t)}</span>
          {mesh && <button className="cut-preview-link" disabled={disabled} onClick={() => openPreview({
            selected:[single.id], angle, algorithm:recutFor === single.id ? recutParameters() : undefined,
            apply:() => recutFor === single.id ? void recut(single.id) : void split(single.id)
          })}>{zh ? "预览" : "Preview"}</button>}
        </h3>
        <label className="region-slider"><span>{t("segments.splitThreshold")}</span>
          <input type="range" min={5} max={90} value={angle} onChange={e => setAngle(Number(e.target.value))} /><output>{angle}°</output>
        </label>
        <div className="region-actions">
          <button className="region-action-edit" disabled={disabled} title={t("segments.splitHint")} onClick={() => void split(single.id)}><WorkspaceIcon name="split" size={15} />{t("segments.splitAlongCreases")}</button>
          <button className="region-action-edit" disabled={disabled} aria-expanded={recutFor === single.id} title={t("segments.resegmentHint")}
            onClick={() => setRecutFor(recutFor === single.id ? null : single.id)}><WorkspaceIcon name="recut" size={15} />{t("segments.resegment")}</button>
          <button onClick={() => isolate(single.id)}><WorkspaceIcon name="isolate" size={15} />{copy.isolate}</button>
          <button disabled={disabled} onClick={() => beginEdit(single)}><WorkspaceIcon name="rename" size={15} />{copy.rename}</button>
        </div>
        {recutFor === single.id && <div className="region-recut">
          <label>{t("segments.resegmentAlgo")}
            <select value={kind} onChange={e => setKind(e.target.value as AlgorithmKind)}>{ALGORITHM_KINDS.map(k => <option key={k} value={k}>{t("segmentPanel.algo." + k)}</option>)}</select>
          </label>
          <label className="region-slider"><span>{kind === "dihedral" ? copy.angle : kind === "fhGraph" ? copy.scale : copy.target}</span>
            <input type="range" min={1} max={48} value={targetCount} onChange={e => setTargetCount(Number(e.target.value))} />
            <output>{kind === "fhGraph" ? targetCount / 10 : targetCount}{kind === "dihedral" ? "°" : ""}</output>
          </label>
          <button disabled={disabled} onClick={() => void recut(single.id)}>{t("segments.resegmentRun")}</button>
        </div>}
      </section>}
      {anchor && <div className="region-operations region-group">
        {mesh && <button disabled={disabled} onClick={() => openPreview({selected:picked, angle, apply:() => void mergePicked()})}>{zh ? "预览合并" : "Preview merge"}</button>}
        <button disabled={disabled} onClick={() => void mergePicked()}>{t("segments.mergeInto", picked.length, displaySegmentName(anchor.name, t))}</button>
        <button onClick={() => visibility(toggleHiddenLabels(hidden, picked))}>{copy.groupVisibility}</button>
      </div>}
      {preview && mesh && preview.mesh === mesh && preview.version === version && !busy && <RegionPreview request={preview} mesh={mesh} close={() => setPreview(null)}/>}
    </section>
  );
}
