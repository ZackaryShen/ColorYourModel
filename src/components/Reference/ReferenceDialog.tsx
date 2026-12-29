import type { TopologyJob, Topology } from "./whiteTopology";
import { analyzeWhiteMesh } from "./whiteAnalysis";
import type { SplitJob, WhiteCut } from "./whiteSplit";
import type { ReverseLimbEvidence } from "./whiteReverseEvidence";
import type { WhiteArticulationEvidence } from "./whiteArticulation";
import figureExtents from "./figureExtents.json";
import { bottomMarkers, unpackFigureReply, type FigureScope, FIGURE_SIDE, directFigureLabels, figureLabels, figureLayers, figureNames, markFigure, spacing, traitNames, type FigureRegion } from "./figure";
import type { StructureGroup, StructureJob } from "./structure";
import { geometryPreview } from "./geometryPreview";
import type { motorcycleMaterials } from "./motorcycleMaterials";
import { correctTail } from "./motorcycleTail";
import { matchesGearLocation } from "./motorcycleGear";
import type { BodyFit } from "./motorcycleSurfaces";
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
} from "react";
import { invoke } from "@tauri-apps/api/core";
import type { MeshData } from "../../types/mesh";
import { decodeMeshResponse } from "../../utils/meshResponse";
import { useAppStore } from "../../store/appStore";
import {
  ReferenceViewport,
  type Axes,
  type LockedView,
  type ReferenceViewportHandle,
} from "./ReferenceViewport";
import { ContourEditor, sideColor } from "./ContourEditor";
import {
  analyzeVision,
  isVisionConfigReady,
  needsHttpOptIn,
  extractLocalPatches,
  MAX_REFERENCE_IMAGES,
  type ReferenceView,
  wasVisionVerified,
  type VisionConfig,
} from "./vision";
import { refineVisionOutlines } from "./localPatches";
import {
  analyzeSemanticReference, bindSemanticRegions, mergeRegisteredAssembly, partitionSemanticCandidates, recoverRegisteredWholeName,
  needsWholePanelShapeCheck, readRegisteredAssembly, candidateHighlight, semanticHighlight, wholePartFaces,
  type SemanticAnalysis, type SemanticCandidate,
} from "./semanticReference";
import { SemanticCandidates } from "./SemanticCandidates";
import { prepareManualCavityLeftWall, suggestSemanticReliefs } from "./semanticRelief";
import { requestedCavitySides, requestsCavityRear } from "./semanticReliefCavity";
import { bindRegisteredDetails, readFilledModelGuide } from "./referenceDetailBinding";
import { bindPhotoMaterials, readPhotoMaterials, reviewObliqueDetails } from "./photoMaterials";
import { bindTireBands, bindWheelPrior, refreshWheelPrior, type WheelPrior } from "./referenceTires";
import { shallowSeam } from "./geometrySeam";
import { axleRegistration } from "./geometryAxles";
import { matchEvidence, regionBounds, visibleEnd } from "./geometryEvidence";
import { geometryAtlas } from "./geometryAtlas";
import { adjacentRegions, bindClasses, pairClasses, reviewViews, type GeometryClass, type ViewHistory } from "./geometryClasses";
import { GeometryReview, useGeometryReview } from "./GeometryReview";
import type { FinishJob, TireJob, TireResult, WheelResult, ReferenceBandJob, RimMaskJob, WhiteReverseJob,
  WhiteArticulationJob } from "./band.worker";
import type { findReferenceRimBand } from "./referenceRim";
import { ReferenceImages, loadReferenceImages, type ReferenceImage } from "./ReferenceImages";
import { editProvider, loadProvider, loadProviderId, removeProviderCredential, restoreSavedProvider, saveProvider } from "./visionProviders";
import { afterPaint, ReferenceProgress } from "./ReferenceProgress";
import { VisionSettings } from "./VisionSettings";
import { captureAssemblyReference, captureReference, readAssemblyPhotoParity } from "./referenceBinding";
import {
  placePair,
  placeWithTip,
  fitInitialMarkings,
  seedCandidates,
  selectCandidates,
  validSource,
  type Candidate,
  type Side,
  type EyeEvidence,
} from "./referencePlacement";
import { circle, inside, isSimple, type Point } from "./referenceGeometry";
import "../Projection/projection.css";
import { VisionRequest } from "./visionRequest";
import "./reference.css";

function isMotorcycle({ subject, category }: Pick<SemanticAnalysis, "subject" | "category">) {
  return /摩托|机车|电单车|motorcycle|motorbike|dirt bike/i.test(subject + " " + category);
}

async function requestReferenceBand<T>(createWorker: () => Worker, job: {mode:"figure-envelope"} | TopologyJob | SplitJob |
  WhiteReverseJob | WhiteArticulationJob | StructureJob | ReferenceBandJob | TireJob | RimMaskJob | FinishJob,
  active: () => boolean): Promise<T | null> {
  try {
    const worker = createWorker();
    return await new Promise<T | null>(resolve => {
      const finish = (result: T | null) => {
        window.clearInterval(check);
        worker.terminate();
        resolve(result);
      };
      const started = performance.now();
      const check = window.setInterval(() => {
        if (!active() || performance.now() - started > 20000) finish(null);
      }, 100);
      worker.onmessage = ({ data }) => finish(data.band ?? null);
      worker.onerror = () => finish(null);
      try { worker.postMessage(job); } catch { finish(null); }
    });
  } catch { return null; }
}

function requestRimBand(mesh: MeshData, images: ReferenceImage[], active: () => boolean) {
  return requestReferenceBand<NonNullable<Awaited<ReturnType<typeof findReferenceRimBand>>>>(
    () => new Worker(new URL("./band.worker.ts", import.meta.url), { type: "module" }),
    { mode: "reference", mesh: { vertices: mesh.vertices, faces: mesh.faces, segmentLabels: mesh.segmentLabels },
      images: images.map(({ pixels }) => pixels) }, active);
}

type ManualWallPreview = NonNullable<Awaited<ReturnType<typeof prepareManualCavityLeftWall>>>;

// A credential write can outlive the settings panel and even the entire dialog.
type ProviderWrite = { remove: boolean; result: Promise<void>; panel: symbol };
const providerWrites = new Map<string, ProviderWrite>();
// Preserve only the retry action across dialog lifetimes, never credential errors.
const failedWrites = new Map<string, "save" | "remove">();

export function ReferenceDialog({
  tab,
  mesh,
  axes,
  onClose,
  applying: externalApplying,
}: {
  tab: number;
  mesh: MeshData;
  axes: Axes;
  onClose: () => void;
  applying?: MutableRefObject<boolean>;
}) {
  const language = useAppStore((s) => s.language);
  const l = (cn: string, en: string) => (language === "zh" ? cn : en);
  const localApplying = useRef(false),
    applying = externalApplying ?? localApplying;
  const activeTab = useAppStore((s) => s.activeTabId);
  const dialog = useRef<HTMLDialogElement>(null),
    viewport = useRef<ReferenceViewportHandle>(null);
  const serial = useRef(0),
    live = useRef(false);
  const preserveOnStop = useRef(false);
  const geometrySources = useRef<number[]>([]);
  const [mode, setMode] = useState<"semantic" | "panda">("semantic");
  const isSemantic = mode === "semantic";
  const [figureScope, setFigureScope] = useState<FigureScope>("auto");
  const [hierarchical, setHierarchical] = useState(false);
  const [focus, setFocus] = useState("");
  const [semanticItems, setSemanticItems] = useState<SemanticCandidate[]>([]);
  const [semanticSubject, setSemanticSubject] = useState<Pick<SemanticAnalysis, "subject" | "category"> | null>(null);
  const [semanticActive, setSemanticActive] = useState("");
  const [pickParts, setPickParts] = useState(false);
  const [sources, setSources] = useState<ReferenceImage[]>([]);
  const [primary, setPrimary] = useState<number>();
  const source = sources.find((item) => item.id === primary) ??
    sources.find((item) => item.view === "front") ?? sources[0];
  const orderedReferences = useMemo(() => source ? [source, ...sources.filter(item => item.id !== source.id)] : [], [source, sources]);
  const [loading, setLoading] = useState(false);
  const loadingRef = useRef(false);
  const nextImageId = useRef(0);
  const [bound, setBound] = useState<Awaited<
      ReturnType<typeof captureReference>
    > | null>(null);
  const revision = bound?.revision ?? null;
  const [assembly, setAssembly] = useState<{ revision: number; mesh: MeshData; originalObjects: boolean; shapeGuide?: string } | null>(null);
  const assemblyMesh = isSemantic && assembly?.revision === revision ? assembly.mesh : undefined;
  const hidden = useMemo(() => new Set(bound?.hidden ?? []), [bound]);
  const [manualLock, setManualLock] = useState<{
    frame: LockedView; preview: ManualWallPreview; revision: number; mesh: MeshData; request: number;
  }>();
  const [manualWall, setManualWall] = useState<{
    faceIndices: number[]; accepted: boolean; revision: number; mesh: MeshData;
  }>();
  const wallLock = manualLock?.revision === revision && manualLock.mesh === assemblyMesh ? manualLock : undefined;
  const wall = manualWall?.revision === revision && manualWall.mesh === assemblyMesh ? manualWall : undefined;
  const authoredPreview = !!assemblyMesh && !assembly?.originalObjects;
  const canLocateWall = authoredPreview && !hidden.size && requestedCavitySides(focus).includes("left");
  const manualWallName = l("凹腔左侧内壁（白模手动确认）", "Left inner wall (manual)");
  const [view, setView] = useState<LockedView | null>(null),
    [items, setItems] = useState<Candidate[]>([]);
  const [active, setActive] = useState<Side>("left"),
    [edit, setEdit] = useState(false);
  const [providerOpen, setProviderOpen] = useState(false);
  const [providerId, setProviderId] = useState(loadProviderId);
  const providerButton = useRef<HTMLButtonElement>(null);
  const providerPanel = useRef<HTMLElement>(null);
  const panelSession = useRef(Symbol());
  const providerRevision = useRef(0);
  const [loadingProvider, setLoadingProvider] = useState(true);
  const [providerWrite, setProviderWrite] = useState(() => providerWrites.get(providerId));
  const [writeFailure, setWriteFailure] = useState(() => failedWrites.get(providerId));
  const writeError = writeFailure === "remove"
    ? l("上次删除未完成。请核对档案并重试删除。", "Previous removal did not complete. Check the profile and retry removal.")
    : writeFailure === "save"
      ? l("上次保存未完成。请核对档案并再次保存。", "Previous save did not complete. Check the profile and save again.")
      : "";
  const [reloadProvider, setReloadProvider] = useState(0);
  const [visionAction] = useState(() => new VisionRequest());
  const [providerConfig, setConfig] = useState<VisionConfig>(() => loadProvider(providerId)),
    [verified, setVerified] = useState(() => wasVisionVerified(providerConfig));
  const providerEndpointReady = isVisionConfigReady(providerConfig);
  const destination = providerConfig.providerType === "astra"
    ? "Astra · Codex CLI (" + providerConfig.model + ")" : providerConfig.endpoint;
  const needsHttpPermission = providerConfig.providerType !== "astra" && needsHttpOptIn(providerConfig.endpoint) && !providerConfig.allowPlainHttp;
  const providerConfigured = providerEndpointReady && !needsHttpPermission && !loadingProvider && !providerWrite;
  const [edgePick, setEdgePick] = useState(false);
  const [busy, setBusy] = useState(false),
    [saving, setSaving] = useState(false),
    [error, setError] = useState(""),
    [note, setNote] = useState("");
  const [viewError, setViewError] = useState("");
  const [analysisStatus, setAnalysisStatus] = useState("");
  const [visionStartedAt, setVisionStartedAt] = useState<number>();
  const [visionResult, setVisionResult] = useState<{ count: number; seconds: number }>();
  const [providerError, setProviderError] = useState("");
  const chosen = items.find((c) => c.source.side === active);
  const accepted = useMemo(() => items.filter((c) => c.accepted), [items]);
  const pairPending = accepted.length === 2 && accepted.some((item) => !item.target);
  const semanticChosen = semanticItems.find(item => item.id === semanticActive);
  const partitioned = useMemo(() => partitionSemanticCandidates(semanticItems), [semanticItems]);
  const viewHistory = useMemo<ViewHistory>(() => new Map(),
    [tab, mesh, bound, language, providerConfig.model, providerConfig.endpoint, providerId]);
  const geometry = useGeometryReview(partitioned, bound?.authoredAssembly, language === "zh");
  const showPhotoTools = !geometry.local || !!source;
  const [rimFit, setRimFit] = useState<{
    original: SemanticCandidate[]; ratio: number;
  } & ({ prior: WheelPrior[]; tire: TireResult | null } | { prior: null; tire: TireResult })>();
  const [initialBike, setInitialBike] = useState<{
    items: SemanticCandidate[]; finishes: ReturnType<typeof motorcycleMaterials>;
  }>();
  const [byMaterial, setByMaterial] = useState(true);
  const [excluded, setExcluded] = useState<string[]>([]);
  const materials = initialBike?.items === semanticItems && geometry.pristine && !wall &&
    assemblyMesh && geometry.preview && rimFit?.prior && source ? initialBike.finishes : null;
  const showMaterials = !!materials && byMaterial;
  const visibleGroups = useMemo(() => materials && byMaterial
    ? materials.filter(m => !excluded.includes(m.color)) : geometry.selected,
    [materials, byMaterial, excluded, geometry.selected]);
  const selected = useMemo(() => visibleGroups
    ? visibleGroups.map(({ name, faceIndices }) => ({ name, faceIndices }))
    : isSemantic
    ? [
        ...partitioned.filter(c => c.accepted && c.faceIndices.length).map(c => ({ name: c.name, faceIndices: c.faceIndices })),
        ...(wall?.accepted ? [{ name: manualWallName, faceIndices: wall.faceIndices }] : []),
      ]
    : accepted.map(c => ({
        name: c.source.side === "left" ? (language === "zh" ? "左眼圈" : "Left eye patch") : (language === "zh" ? "右眼圈" : "Right eye patch"),
        faceIndices: c.faceIndices,
      })), [accepted, isSemantic, language, partitioned, wall, manualWallName, visibleGroups]);
  const highlights = useMemo(() => visibleGroups ?? (isSemantic
    ? [
        ...partitioned.flatMap((c, i) => c.accepted && c.faceIndices.length ? [{ faceIndices: c.faceIndices, color: candidateHighlight(c, i) }] : []),
        ...(wall?.accepted ? [{ faceIndices: wall.faceIndices, color: semanticHighlight(partitioned.length) }] : []),
        ...(wallLock ? [{ faceIndices: wallLock.preview.proposal.faceIndices, color: "#65e9ff" }] : []),
      ]
    : accepted.map(c => ({ faceIndices: c.faceIndices, color: sideColor(c.source.side) }))),
  [accepted, isSemantic, partitioned, wall, wallLock, visibleGroups]);
  const overlap = useMemo(() => {
    const seen = new Set<number>();
    for (const region of selected) for (const face of region.faceIndices) {
      if (seen.has(face)) return true;
      seen.add(face);
    }
    return false;
  }, [selected]);
  const ready = (!!view || !!wall || (!!geometry.local && geometry.groups.length > 1)) && !wallLock && revision !== null && selected.length > 0 &&
    selected.every(c => c.faceIndices.length > 0) && !overlap && activeTab === tab &&
    (isSemantic || accepted.every(c => isSimple(c.contour)));
  const hasCandidates = isSemantic ? semanticItems.length > 0 : items.length > 0;
  const selectedSemanticItems = semanticItems.filter(item => item.accepted && item.faceIndices.length);
  const canAppendView = !semanticItems.some(item => item.structural) && !!assemblyMesh && !overlap && selectedSemanticItems.length > 0 &&
    selectedSemanticItems.every(item => !item.contour.length && !item.projection && !item.geometryRelief);
  const aspect = source ? source.pixels.width / source.pixels.height : 1;
  useLayoutEffect(() => {
    const el = dialog.current!;
    if (!el.open) el.showModal();
    live.current = true;
    let binding = true;
    captureReference(tab)
      .then((value) => {
        if (binding) setBound(value);
      })
      .catch((e) => {
        if (binding) setError(String(e));
      });
    return () => {
      live.current = false;
      binding = false;
      serial.current++;
      visionAction.stop();
      el.close();
    };
  }, [tab, mesh]);
  useEffect(() => {
    if (providerOpen) providerPanel.current?.focus();
  }, [providerOpen]);
  useEffect(() => {
    if (activeTab !== tab && !applying.current) onClose();
  }, [activeTab, tab, onClose, applying]);

  useEffect(() => {
    if (providerWrites.has(providerId)) return;
    let mounted = true;
    const revision = providerRevision.current;
    setLoadingProvider(true);
    setProviderError("");
    const current = loadProvider(providerId);
    restoreSavedProvider(providerId, current)
      .then((restored) => {
        if (!mounted || revision !== providerRevision.current || restored === current) return;
        editProvider(providerId, restored);
        setConfig(restored);
        setVerified(wasVisionVerified(restored));
      })
      .catch((error) => {
        if (mounted && revision === providerRevision.current)
          setProviderError(String(error));
      })
      .finally(() => {
        if (mounted) setLoadingProvider(false);
      });
    return () => { mounted = false; };
  }, [providerId, reloadProvider]);

  function clearResult(keepManualWall = false) {
    visionAction.stop();
    serial.current++;
    preserveOnStop.current = false;
    setItems([]);
    setSemanticItems([]);
    geometry.reset();
    setInitialBike(undefined);
    setByMaterial(true);
    setExcluded([]);
    geometrySources.current = [];
    setRimFit(undefined);
    setSemanticSubject(null);
    setSemanticActive("");
    setPickParts(false);
    setManualLock(undefined);
    if (!keepManualWall) setManualWall(undefined);
    setView(null);
    setEdit(false);
    setEdgePick(false);
    setError("");
    setNote("");
    setVisionStartedAt(undefined);
    setVisionResult(undefined);
    setBusy(false);
  }
  async function toggleAssemblyView(originalObjects = false) {
    if (!bound || busy || saving) return;
    clearResult();
    if (assemblyMesh) {
      setAssembly(null);
      return;
    }
    const request = serial.current;
    setBusy(true);
    setAnalysisStatus(l("正在读取原始装配…", "Loading the authored assembly…"));
    try {
      const shapeGuide = bound.authoredAssembly?.length === 1 ? viewport.current?.shapeGuide?.() : undefined;
      const mesh = await captureAssemblyReference(tab, bound.revision, bound.mesh.faceCount, originalObjects);
      if (request === serial.current) setAssembly({ revision: bound.revision, mesh, shapeGuide, originalObjects });
    } catch (failure) {
      if (request === serial.current) setError(String(failure));
    } finally {
      if (request === serial.current) setBusy(false);
    }
  }

  async function addImages(files: File[]) {
    if (!files.length || loadingRef.current) return;
    clearResult(true);
    const selected = files.slice(0, MAX_REFERENCE_IMAGES - sources.length);
    const id = nextImageId.current;
    nextImageId.current += selected.length;
    loadingRef.current = true;
    setLoading(true);
    const results = await loadReferenceImages(selected, id);
    loadingRef.current = false;
    if (!live.current) return;
    setLoading(false);
    setSources((previous) => [
      ...previous,
      ...results.flatMap((result) => result.status === "fulfilled" ? [result.value] : []),
    ]);
    const problems = results.flatMap((result, index) =>
      result.status === "rejected" ? [selected[index].name] : [],
    );
    if (problems.length)
      setError(l("无法读取以下图片（支持不超过 25 MB 的 PNG、JPEG、WebP）", "Could not load these images (PNG, JPEG or WebP up to 25 MB)") + " · " + problems.join(", "));
    else if (selected.length < files.length)
      setError(l("最多保留 5 张参考图。", "Up to five reference images can be kept."));
  }
  function writeProvider(remove: boolean) {
    const pending = providerWrites.get(providerId);
    if (pending) return pending.result;
    const result = (remove
      ? removeProviderCredential(providerId, providerConfig)
      : saveProvider(providerId, providerConfig)
    ).then(() => {
      failedWrites.delete(providerId);
    }, error => {
      failedWrites.set(providerId, remove ? "remove" : "save");
      throw error;
    }).finally(() => providerWrites.delete(providerId));
    const write = { remove, result, panel: panelSession.current };
    providerWrites.set(providerId, write);
    setWriteFailure(undefined);
    setProviderWrite(write);
    return result;
  }
  useEffect(() => {
    if (!providerWrite) return;
    const revision = providerRevision.current;
    let mounted = true;
    function finish() {
      if (!mounted || revision !== providerRevision.current) return false;
      setProviderWrite(undefined);
      setLoadingProvider(false);
      return true;
    }
    providerWrite.result.then(() => {
      if (!finish()) return;
      setWriteFailure(undefined);
      if (providerWrite.remove) updateProvider("custom", loadProvider("custom"), true);
      else setProviderError("");
    }, () => {
      if (finish() && providerWrite.panel !== panelSession.current)
        setWriteFailure(failedWrites.get(providerId));
    });
    return () => { mounted = false; };
  }, [providerWrite]);

  function updateProvider(id: string, next: VisionConfig, keepPreview = false) {
    if (!keepPreview && !geometry.local) clearResult(true);
    setWriteFailure(failedWrites.get(id));
    setProviderWrite(providerWrites.get(id));
    providerRevision.current++;
    if (providerId !== id) {
      setLoadingProvider(true);
      setProviderError("");
    }
    editProvider(id, next);
    setProviderId(id);
    setConfig(next);
    setVerified(wasVisionVerified(next));
  }
  function closeProvider() {
    panelSession.current = Symbol();
    setWriteFailure(failedWrites.get(providerId));
    setProviderOpen(false);
    providerButton.current?.focus();
  }
  function cancelWallLock() {
    serial.current++;
    setManualLock(undefined);
    setError("");
  }
  async function locateManualWall() {
    const control = viewport.current;
    if (!canLocateWall || !assemblyMesh || !control || revision === null || busy || saving || loading || wallLock) return;
    const request = ++serial.current;
    const stillCurrent = () => live.current && request === serial.current && useAppStore.getState().activeTabId === tab;
    setEdit(false);
    setPickParts(false);
    setError("");
    setNote("");
    setVisionStartedAt(undefined);
    setBusy(true);
    setAnalysisStatus(l("正在查找可点选的左内壁…", "Finding a selectable left inner wall…"));
    try {
      await afterPaint();
      if (!stillCurrent()) return;
      const frame = await control.capture("semantic", stillCurrent);
      if (!stillCurrent()) return;
      const target = frame.semantic;
      const model = await target?.reliefModel(stillCurrent);
      const preview = target && model && stillCurrent()
        ? await prepareManualCavityLeftWall(model, target.parts, stillCurrent)
        : null;
      if (!stillCurrent()) return;
      if (preview) setManualLock({ frame, preview, revision, mesh: assemblyMesh, request });
      else setNote(l("当前视角没有可点选的左内壁，请转动白模再试。", "The left inner wall is unavailable from this view. Rotate the model and try again."));
    } catch (failure) {
      if (stillCurrent()) setError(String(failure));
    } finally {
      if (stillCurrent()) setBusy(false);
    }
  }
  function pickManualWall(point: Point) {
    if (!wallLock || busy || saving || wallLock.request !== serial.current || useAppStore.getState().activeTabId !== tab) return;
    if (!wallLock.preview.acceptsPick(point, wallLock.frame.pickFace(point))) {
      setError(l("请点选高亮内壁的内部，避开边缘。", "Pick inside the highlighted wall, away from the edges."));
      return;
    }
    const faceIndices = [...new Set([...(wall?.faceIndices ?? []), ...wallLock.preview.proposal.faceIndices])].sort((a, b) => a - b);
    setManualWall({ revision: wallLock.revision, mesh: wallLock.mesh, faceIndices, accepted: true });
    cancelWallLock();
  }
  async function inspectMesh() {
    if (visionAction.running) return;
    const local = geometry.local;
    const scene = viewport.current;
    if (!bound || !local || !scene || !providerConfigured || busy || saving || loading || applying.current) return;
    const request = ++serial.current;
    const current = () => request === serial.current && live.current;
    preserveOnStop.current = true;
    setBusy(true);
    setError("");
    setNote("");
    setVisionStartedAt(performance.now());
    geometry.setPicking(false);
    const steps = {
      initial: l("正在识别白模的三个视角…", "Inspecting three mesh views…"),
      split: l("OpenSCAD 正在检查部件连接处…", "Checking joins with OpenSCAD…"),
      rotate: l("正在换角度核对分区…", "Checking regions from new angles…"),
      detail: l("正在放大复核有分歧的部位…", "Reviewing close-ups of disputed regions…"),
      verify: l("正在核对肢体连接与支撑…", "Checking limb connections and supports…"),
    };
    setAnalysisStatus(steps.initial);
    const config = visionAction.start(providerConfig);
    try {
      await afterPaint();
      const result = await analyzeWhiteMesh(local.groups,bound.mesh.faceCount,{
        current, status: step => setAnalysisStatus(steps[step]),
        reviewReady: result => { if (current()) geometry.showWhite(result); },
        topology: (groups,skeleton) => requestReferenceBand<Topology>(
          () => new Worker(new URL("./band.worker.ts",import.meta.url),{type:"module"}),
          {mode:"white-topology",mesh:{vertices:bound.mesh.vertices,faces:bound.mesh.faces},groups,skeleton},current),
        capture: (review,roll) => scene.meshViews(review,roll),
        inspect: ({images,visible,boxes,links,joints,contacts,paths,limbs},detail) => invoke("inspect_white_mesh",{
          config,images,visible,boxes,links,detail,language,...(joints?.length ? {joints} : {}),
          ...(contacts.length ? {contacts} : {}),...(paths.length ? {paths} : {}),...(limbs.length ? {limbs} : {}),
        }),
        cut: (groups,requested,branches,exclude,anchorPlan,anchorContacts,cuffPlan) => requestReferenceBand<WhiteCut[]>(
          () => new Worker(new URL("./band.worker.ts",import.meta.url),{type:"module"}),
          {mode:"white-split",mesh:{vertices:bound.mesh.vertices,faces:bound.mesh.faces},
            groups,requested,branches,exclude,anchorPlan,anchorContacts,cuffPlan},current),
        measureReverse: (groups,branches,plan,contacts) => requestReferenceBand<ReverseLimbEvidence[]>(
          () => new Worker(new URL("./band.worker.ts",import.meta.url),{type:"module"}),
          {mode:"white-reverse",mesh:{vertices:bound.mesh.vertices,faces:bound.mesh.faces},groups,branches,plan,contacts},current),
        measureArticulation: (groups,branches,plan,contacts,anchors,joins) => requestReferenceBand<WhiteArticulationEvidence[]>(
          () => new Worker(new URL("./band.worker.ts",import.meta.url),{type:"module"}),
          {mode:"white-articulation",mesh:{vertices:bound.mesh.vertices,faces:bound.mesh.faces},
            groups,branches,plan,contacts,anchors,joins},current),
      });
      if (!current()) return;
      if (!result) setNote(l("没有可核对的名称，已保留原分区。","No usable labels. Original regions kept."));
      else {
        geometry.showWhite(result);
        if (local.groups.length === 1 && !result.cuts.length)
          setNote(l("未找到可拆分的连接处，请尝试种子工具。", "No separable join found. Try manual seeds."));
      }
    } catch (e) {
      if (current()) setError(l("已保留原分区。","Original regions kept. ")+String(e));
    } finally {
      visionAction.finish(config);
      if (current()) {
        preserveOnStop.current = false;
        setVisionStartedAt(undefined);
        setBusy(false);
      }
    }
  }
  async function previewLocalGeometry() {
    if (!bound || busy || saving || loading || applying.current || hidden.size || wallLock || wall) return;
    clearResult();
    const request = serial.current;
    setBusy(true);
    setVisionStartedAt(performance.now());
    setAnalysisStatus(l("正在本地分析折角、平面和多视角边界…", "Analyzing creases, planes and multiple views locally…"));
    try {
      await afterPaint();
      if (request !== serial.current) return;
      const labels = await invoke<number[]>("reference_geometry_labels", {
        tabId: tab, revision: bound.revision, localOnly: true,
      });
      if (request !== serial.current) return;
      const ranges = bound.authoredAssembly?.length ? bound.authoredAssembly :
        [{ firstFace: 0, endFace: bound.mesh.faceCount }];
      const preview = labels.length === bound.mesh.faceCount && geometryPreview([], labels, ranges, language === "zh");
      if (!preview) throw Error(l("分区与白模不匹配，请重新打开预览。", "Mesh mismatch. Reopen the preview."));
      const count = geometry.showLocal(preview);
      if (preview.groups.length < 2) {
        setNote(l("仅识别到一个整体。可用 AI 检查连接处，或用种子工具手动分区。",
          "Only one region found. Check joins with AI or use manual seeds."));
        return;
      }
      setNote(l("按形状分区，编号不代表部件名称。", "Regions follow shape. Numbers are not part names.") +
        (count < preview.groups.length ? l(` 默认勾选面片数最多的 ${count} 区，其余可点选添加。`,
          ` Selected the ${count} largest by face count. Pick more on the model.`) : ""));
    } catch (e) {
      if (request === serial.current) setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (request === serial.current) {
        setVisionStartedAt(undefined);
        setBusy(false);
      }
    }
  }
  async function analyze(ai: boolean, strategy: "replace" | "append" | "relief" | "structure" | "figure" = "replace") {
    if (visionAction.running) return;
    if (
      !source ||
      (ai && !providerConfigured) ||
      revision === null ||
      !viewport.current ||
      applying.current ||
      loading ||
      busy || wallLock
    )
      return;
    const previousView = strategy === "append" && canAppendView ? view : null;
    const retained = previousView ? selectedSemanticItems : [];
    if (retained.length) {
      serial.current++;
      preserveOnStop.current = true;
      setError("");
      setNote("");
      setEdit(false);
      setPickParts(false);
      setVisionResult(undefined);
    } else {
      clearResult(true);
    }
    const request = serial.current;
    setBusy(true);
    const startedAt = performance.now();
    if (ai) setVisionStartedAt(startedAt);
    setAnalysisStatus(l("正在准备白模视图…", "Preparing the model view…"));
    const config = ai ? visionAction.start(providerConfig) : providerConfig;
    try {
      await afterPaint();
      if (request !== serial.current) return;
      const stillCurrent = () => request === serial.current;
      const frame = await viewport.current.capture(strategy === "structure" || strategy === "figure" ? "geometry" : isSemantic ? "semantic" : undefined, stillCurrent);
      if (request !== serial.current) return;
      setAnalysisStatus(ai
        ? l("正在等待视觉模型…", "Waiting for the vision model…")
        : l("正在提取暗色轮廓…", "Extracting dark contours…"));
      if (!ai) await afterPaint();
      if (request !== serial.current) return;
      const references = orderedReferences.map(({ url, view }) => ({ dataUrl: url, view }));
      if (isSemantic) {
        if (strategy === "figure" && bound) {
          const guide = frame.figureGuide?.();
          if (!guide?.points.length) throw Error(l("请放大人物，让目标清晰可见。", "Zoom in on the figure."));
          setAnalysisStatus(l("正在核对参考图与白模…", "Checking photos against the model…"));
          const check = await invoke<{ matched: boolean; excluded: number[] }>(
            "check_figure_reference", { config, references, cleanView: frame.image, hierarchical },
          );
          if (!stillCurrent()) return;
          const matched = references.filter((_, i) => !check.excluded.includes(i + 1));
          if (!check.matched || !matched.length) {
            throw Error(l("参考图与白模不符或可见特征不足。请核对主图，散件可尝试独立件初筛。",
              "Insufficient agreement between photos and model. Check the primary photo or try separate pieces."));
          }
          setAnalysisStatus(hierarchical
            ? l("正在区分人物、服装、装备与场景…", "Separating the figure, clothing, gear and scene…")
            : l("正在识别人物部位…", "Identifying figure parts…"));
          const markedView = await markFigure(frame.image, guide.points);
          if (!stillCurrent()) return;
          const spacingWorld = guide.span * spacing / FIGURE_SIDE;
          const bottom = bottomMarkers(bound.mesh, guide.points, axes.up, spacingWorld);
          const requestPoints = {
            scope: figureScope, bottom,
            config, references: matched, cleanView: frame.image, markedView,
            points: hierarchical ? guide.points.map(({ x, y }) => [x, y]) : null,
          };
          const reply = await invoke<unknown>("classify_figure_points", { ...requestPoints, parents: null });
          const result = unpackFigureReply(reply, guide.points, figureScope, { bottom, flat: guide.flat });
          if (!stillCurrent()) return;
          const plan = hierarchical ? figureLayers(result, guide.points.length) : null;
          let detail: unknown;
          if (plan?.refine.dots.some(Boolean)) {
            setAnalysisStatus(l("正在按大类细分身体部位、衣物和装备…", "Refining body parts, garments and gear…"));
            detail = unpackFigureReply(await invoke<unknown>("classify_figure_points",
              { ...requestPoints, parents: plan.refine }), guide.points);
            if (!stillCurrent()) return;
          }
          const { labels, conflicts, review, paintOnly, extent, cuts } = plan
            ? figureLabels(plan, detail)
            : directFigureLabels(result, guide.points.length);
          if (!labels.some(Boolean) && cuts) throw Error(l(
            "已跳过截面和装配面，未找到可分区的外表面。请旋转模型后重试。",
            "No supported exterior after skipping cut and mating surfaces. Rotate the model and retry.",
          ));
          if (!labels.some(Boolean) && paintOnly) throw Error(l(
            "参考图细节只见于涂装，白模上没有可确认的对应形状。",
            "The reference markings have no confirmed shape on this mesh.",
          ));
          if (!labels.some(Boolean)) throw Error(l("参考图与当前盘缺少可核对的人物特征。请换视角或尝试独立件初筛。",
            "No supported figure features. Try another angle or check separate pieces."));
          setAnalysisStatus(l("正在按曲面与折角划分人物部件…", "Growing figure regions along the surface…"));
          const profile = await requestReferenceBand<number[][]>(
            () => new Worker(new URL("./band.worker.ts", import.meta.url), { type: "module" }),
            {mode:"figure-envelope"}, stillCurrent);
          if (!stillCurrent()) return;
          if (!profile) throw Error(l("人物范围模板生成失败。", "Could not build the figure envelope."));
          const groups = await invoke<FigureRegion[]>("grow_figure_regions", {
            tabId: tab, revision, input: { labels, faces: guide.points.map(p => p.face), profile,
              spacing: spacingWorld, sectionUp: extent ? axes.up : null, direction: guide.towardCamera },
          });
          if (!stillCurrent()) return;
          if (!groups.length) throw Error(l("定位点相互冲突，请调整视角。", "Conflicting landmarks. Adjust the view."));
          const counts = new Map<string, number>();
          setView(frame);
          setVisionResult({ count: groups.length, seconds: Math.round((performance.now() - startedAt) / 1000) });
          setSemanticSubject({ subject: l("人物与场景", "Figure and scene"),
            category: hierarchical ? l("层级识别", "Hierarchical") : l("直接识别", "Direct") });
          const preview = groups.map<SemanticCandidate>(({ part, faceIndices, seeds }, i) => {
            const sites = new Set(seeds.map(id => plan?.refine.dots[id - 1]?.zone));
            const figureZone = sites.size === 1 ? plan?.refine.dots[seeds[0] - 1]?.zone ?? undefined : undefined;
            const figureReview = seeds.some(id => review.has(id));
            const n = (counts.get(part) ?? 0) + 1;
            counts.set(part, n);
            const name = figureNames[part][language === "zh" ? 0 : 1];
            return {
              id: "figure-" + i, kind: "part", structural: true, figurePart: part, accepted: !figureReview,
              figureZone, figureReview, faceIndices,
              name: n === 1 ? name : name + " " + n, color: null, anchor: null, partIds: [], contour: [],
              evidence: { image: 0, point: [0, 0] },
            };
          });
          setSemanticItems(preview);
          const pending = preview.filter(item => item.figureReview).length;
          const traits = plan?.refine.traits.map(t => traitNames[t][language === "zh" ? 0 : 1]).join(" · ");
          const used = groups.reduce((sum, g) => sum + g.seeds.length, 0);
          setNote([
            extent && figureExtents[extent].name[language === "zh" ? 0 : 1],
            traits,
            cuts && l(`已跳过 ${cuts} 个截面或装配面定位点。`, `Cut or mating surface markers skipped: ${cuts}.`),
            l(`采用 ${matched.length}/${references.length} 张图、${used}/${labels.length} 个定位点。`,
              `Used ${matched.length}/${references.length} photos and ${used}/${labels.length} landmarks.`),
            conflicts && l(`已跳过 ${conflicts} 个冲突点。`, `Conflicting landmarks skipped: ${conflicts}.`),
            paintOnly && l(`${paintOnly} 个点只见涂装，未分区。`, `Paint-only points skipped: ${paintOnly}.`),
            pending && l(`${pending} 个细节或跨类候选默认未勾选，请逐项预览。`,
              `${pending} fine or disputed regions start unchecked. Select to preview.`),
            l("请旋转检查遮挡和衣物交界，可改类或取消勾选。",
              "Rotate to check seams. Change or uncheck incorrect categories."),
          ].filter(Boolean).join(" "));
          return;
        }
        if (strategy === "structure" && bound) {
          const check = await invoke<{ matched: boolean; subject: string; base: boolean; excluded: number[] }>(
            "check_reference_structure", { config, references, targetDataUrl: frame.image, language },
          );
          if (!stillCurrent()) return;
          setAnalysisStatus(l("正在核对独立件和底座…", "Checking separate pieces and base…"));
          const { vertices, faces } = bound.mesh;
          const groups = await requestReferenceBand<StructureGroup[]>(
            () => new Worker(new URL("./band.worker.ts", import.meta.url), { type: "module" }),
            { mode: "structure", mesh: { vertices, faces }, base: check.base }, stillCurrent);
          if (!stillCurrent()) return;
          if (!groups?.length) throw Error(l("未找到可分离的零件或圆底座。可改用「建议语义分区」。",
            "No separate parts or circular base found. Try Suggest semantic regions."));
          setView(frame);
          setSemanticSubject({ subject: check.matched ? check.subject : l("仅几何", "Geometry only"), category: l("结构初筛", "Structure") });
          setSemanticItems(groups.map(({kind,faceIndices}, i) => ({
            id: "structure-" + i, kind: "part", faceIndices, accepted: true, partIds: [], contour: [],
            name: kind === "cap" ? l("顶部组件", "Top assembly") : kind === "body" ? l("主体", "Body") : kind === "plinth" ? l("圆底座", "Round base")
              : l("独立件 ", "Piece ") + (i+1),
            color: null, anchor: null, structural: true, evidence: {image: 0, point:[0,0]},
          })));
          setNote(!check.matched ? l("AI 未核对到相符的主体，仅显示本地网格分区。", "Subject not verified. Showing local mesh regions only.") : l("按网格分离零件，AI 只核对主体与底座。请检查内壳及接缝。",
            "Mesh boundaries separate pieces. AI checks the subject and stand. Review internal shells and seams.") +
            (check.excluded.length ? l(" 略过图 ", " Skipped images ") + check.excluded.join(", ") : ""));
          return;
        }
        if (!frame.semantic) throw Error(l("无法准备白模零件视图。", "Could not prepare the numbered model view."));
        const sideSlots = references.flatMap(({ view }, slot) => view === "side" || view === "unknown" ? [slot] : []);
        const sourceObjectMaterials = assembly?.originalObjects && !!assemblyMesh &&
          strategy !== "relief" && !focus.trim() && !hidden.size && !retained.length;
        const checkSidePhotoParity = sourceObjectMaterials && references.length > 1 && sideSlots.length > 0;
        const parity = (authoredPreview || checkSidePhotoParity) && revision !== null
          ? await readAssemblyPhotoParity(tab, revision, references.map(reference => reference.dataUrl))
              .catch(() => undefined)
          : undefined;
        if (!stillCurrent()) return;
        const sourceSlots = references.flatMap((_, index) => parity?.[index] === "reflected" ? [] : [index]);
        const reflected = references.length - sourceSlots.length;
        if (!sourceSlots.length) {
          setError(l("参考图与原始工程照片左右相反。请使用同向照片。", "The reference is a mirror of the original project photo. Use the original orientation."));
          return;
        }
        const sources = sourceSlots.map(index => references[index]);
        const assemblyCamera = authoredPreview && (strategy === "relief" || !focus.trim()) && !hidden.size
          ? frame.semantic.assemblyCamera : undefined;
        const cavityRequest = requestsCavityRear(focus) || requestedCavitySides(focus).length > 0;
        const verifyArchiveSource = strategy === "relief" && assemblyMesh && assemblyCamera &&
          revision !== null ? (image: string, proof: {
            size: [number, number]; mask: string; point: Point;
          }) => invoke<boolean>("check_cavity_rear_reference", { tabId: tab, revision, image, proof }) : undefined;
        const certifyDirectOrigins = strategy === "relief" && !!assemblyCamera && cavityRequest;
        const registration = authoredPreview && revision !== null && (strategy === "relief" || !focus.trim()) &&
          (assemblyCamera || sources.length > 1 || sourceSlots.some(index => parity?.[index] === "direct"))
          ? readRegisteredAssembly(tab, revision, sources.map(source => source.dataUrl), assemblyCamera,
            strategy === "relief", certifyDirectOrigins)
            .catch(() => undefined)
          : Promise.resolve(undefined);
        if (strategy === "relief") {
          setAnalysisStatus(l("正在核对参考图并匹配局部表面…", "Checking photos and matching local surfaces…"));
          const registered = await registration;
          if (!stillCurrent()) return;
          const matched = await suggestSemanticReliefs({
            config, references: sources, viewpoints: registered?.viewpoints, bracketReliefs: registered?.bracketReliefs,
            directImageSlots: registered?.directImageSlots, cavityHosts: registered?.witnesses,
            verifyCavitySource: cavityRequest ? verifyArchiveSource : undefined,
            verifyRearSlotSource: verifyArchiveSource,
            targetDataUrl: frame.semantic.image, focus: focus.trim(), language,
            partIds: frame.semantic.parts, reliefModel: frame.semantic.reliefModel,
          }, stillCurrent);
          if (!stillCurrent()) return;
          const candidates = matched.map(region => ({ ...region, evidence: {
            ...region.evidence, image: sourceSlots[region.evidence.image - 1] + 1,
          } }));
          setView(frame);
          setSemanticItems(candidates);
          setSemanticActive(candidates.find(candidate => candidate.accepted)?.id ?? candidates[0]?.id ?? "");
          if (candidates.length) {
            setVisionResult({ count: candidates.length, seconds: Math.round((performance.now() - startedAt) / 1000) });
          } else {
            setError(l("没有核对到与参考图相符的局部表面。可以旋转白模后重试。",
              "No local surface matched the photos. Reorient the model and try again."));
          }
          if (reflected) setNote(l(`已跳过 ${reflected} 张左右镜像参考图。`, `Skipped ${reflected} mirrored reference images.`));
          return;
        }
        const shapeGuide = assemblyMesh && frame.semantic.parts.size === 1 ? assembly?.shapeGuide : frame.semantic.shapeGuide;
        const sideImages = sideSlots.filter(slot => sourceSlots.includes(slot));
        const ranges = bound?.authoredAssembly?.map(({ firstFace, endFace }) => ({ firstFace, endFace }));
        // The pair test needs two complete rings on each object. Skip tiny assemblies.
        const tryOblique = sources.some(ref => ref.view === "oblique") &&
          ranges && ranges.filter(r => r.endFace - r.firstFace >= 2 * 24).length >= 2;
        const allowUnmeasured = !sideImages.some(i => references[i].view === "side");
        const wheelFit = sourceObjectMaterials && assemblyMesh && ranges && (sideImages.length || tryOblique)
          ? requestReferenceBand<WheelResult>(
              () => new Worker(new URL("./band.worker.ts", import.meta.url), { type: "module" }),
              { mode: "wheels", allowUnmeasured, mesh: { vertices: assemblyMesh.vertices, faces: assemblyMesh.faces }, ranges,
                images: sideImages.map(slot => ({ slot, pixels: orderedReferences[slot].pixels })) }, stillCurrent)
          : null;
        const [result, registered, labels] = await Promise.all([
          analyzeSemanticReference(config, sources, frame.semantic.image,
            Array.from(frame.semantic.parts.keys()), language, focus.trim(),
            shapeGuide,
            !!assemblyMesh, frame.semantic.wholePartIds),
          registration,
          sourceObjectMaterials && bound?.authoredAssembly
            ? invoke<number[]>("reference_geometry_labels", { tabId: tab, revision }).catch(() => null)
            : undefined,
        ]);
        if (!stillCurrent()) return;
        setAnalysisStatus(l("正在匹配白模部件和表面…", "Matching model parts and surfaces…"));
        await afterPaint();
        if (!stillCurrent()) return;
        const grounded = frame.semantic.shapeGuide
          ? await bindRegisteredDetails(result.regions, frame.image, sourceSlots.map(index => orderedReferences[index]))
              .catch(() => result.regions.filter(region => !region.projection))
          : result.regions;
        if (!stillCurrent()) return;
        const witnesses = registered?.witnesses ?? [];
        const checkedShape = shapeGuide && !focus.trim() && grounded.some(needsWholePanelShapeCheck);
        const filledProfile = checkedShape ? await readFilledModelGuide(shapeGuide).catch(() => false) : false;
        if (!stillCurrent()) return;
        const recoveredName = !focus.trim() && witnesses.length ? await recoverRegisteredWholeName({
          config, references: sources, targetDataUrl: frame.semantic.image, target: frame.semantic, regions: grounded,
          witnesses, language, filledProfile,
        }).catch(() => undefined) : undefined;
        const namedRegions = recoveredName ? [...grounded, recoveredName] : grounded;
        const recoveredFilledProfile = shapeGuide && !checkedShape && recoveredName && needsWholePanelShapeCheck(recoveredName)
          ? await readFilledModelGuide(shapeGuide).catch(() => false) : false;
        if (!stillCurrent()) return;
        const observed = mergeRegisteredAssembly(namedRegions,
          witnesses, frame.semantic, (id, description) => {
          if (description === "green") return l("绿色小部件", "Small green part");
          if (description === "recessed-yellow-top") return l("顶部黄色带槽部件", "Recessed yellow top piece");
          if (description === "registered-side") return l("侧边零件 " + id, "Side part " + id);
          return l("装配零件 " + id, "Assembly part " + id);
        }, sources.length, registered?.compactRanges, result.duplicateRegions, registered?.sideRanges, filledProfile || recoveredFilledProfile);
        const mapped = observed.map(region => ({
          ...region,
          evidence: { ...region.evidence, image: sourceSlots[region.evidence.image - 1] + 1 },
        }));
        let candidates = await bindSemanticRegions(mapped, frame.semantic, stillCurrent);
        if (!stillCurrent()) return;
        const [onlyPart] = frame.semantic.parts.entries();
        const nativeMesh = bound?.mesh;
        let analysisNote = result.message;
        const vessel = /杯|桶|容器|罐|花盆|\b(?:cup|mug|tumbler|goblet|bucket|container|pot|jar)\b/i.test(
          result.subject + " " + result.category,
        );
        if (vessel && nativeMesh && !assemblyMesh && !hidden.size && !focus.trim() && !retained.length &&
            candidates.filter(candidate => candidate.accepted).length <= 2 &&
            frame.semantic.parts.size === 1 && onlyPart[1].length === nativeMesh.faceCount) {
          setAnalysisStatus(l("正在拟合杯口色带…", "Fitting the rim band…"));
          const rim = await requestRimBand(nativeMesh, sourceSlots.map(index => orderedReferences[index]), stillCurrent);
          if (!stillCurrent()) return;
          if (rim) {
            const ref = rim.reference;
            const region = (id: string, name: string, faces: number[], point: Point, rgb: number[]): SemanticCandidate => ({
              id, name, kind: "material", accepted: true, faceIndices: faces, geometryRelief: true,
              color: "#" + rgb.map(value => value.toString(16).padStart(2, "0")).join(""),
              evidence: { image: sourceSlots[ref.image - 1] + 1, point },
              partIds: [onlyPart[0]], contour: [], anchor: null,
            });
            candidates = [
              region("rim-band", l("杯口色带", "Rim band"), rim.band, ref.stripePoint, ref.stripe),
              region("rim-body", l("杯身", "Cup body"), rim.body, ref.bodyPoint, ref.body),
            ];
            analysisNote = l("已沿圆形杯口拟合整圈色带，可旋转模型核对背面。",
              "The band was fitted around the rim. Rotate the model to check the back.");
          }
        }
        let bodyFit: BodyFit | undefined;
        const bike = isMotorcycle(result);
        if (bike && sourceObjectMaterials && assemblyMesh && bound?.authoredAssembly) {
          const reviewed = reviewObliqueDetails(candidates, references.map(ref => ref.view));
          const needsReview = reviewed.some((item, index) => item.accepted !== candidates[index].accepted);
          candidates = reviewed;
          if (wheelFit && ranges) {
            setAnalysisStatus(l("正在用 OpenSCAD 核对轮胎与轮辋…", "Checking tire and rim templates with OpenSCAD…"));
            const fit = await wheelFit;
            if (!stillCurrent()) return;
            const tire = fit?.tire && sideImages.includes(fit.tire.slot) ? fit.tire : null;
            const prior = fit?.prior && (allowUnmeasured || tire) ? fit.prior : null;
            const templated = prior && bindWheelPrior(candidates, prior, language === "zh", tire);
            if (templated && prior) {
              bodyFit = fit?.bodyFit;
              setRimFit({ prior, tire, original: candidates, ratio: 50 });
              candidates = templated;
              analysisNote = tire
                ? l("OpenSCAD 已按侧图与双面折线分轮。请核对轮心和轮缘过渡区。", "OpenSCAD fitted both wheels to the side photo and lip creases. Check centres and transitions.")
                : l("OpenSCAD 已按双面折线分轮。无正侧图，轮内边界为几何估计，未指定颜色。", "OpenSCAD used bilateral creases. Without a side view the inner boundaries are estimates. Colors are unset.");
            } else if (tire && !prior) {
              const refined = bindTireBands(candidates, tire, ranges, frame.semantic.parts, language === "zh");
              if (refined) {
                const hasRims = refined.some(c => c.id === "paired-rims");
                if (hasRims) setRimFit({ prior: null, tire, original: candidates, ratio: 50 });
                candidates = refined;
                analysisNote = hasRims
                  ? l("已按侧图分开轮胎外圈和轮辋，请核对轮心和边缘。", "Photo-based tire bands and rims. Check hubs and edges.")
                  : l("已按侧图提取前后轮胎外圈，轮内表面可单独复核。", "Tire bands follow the side photo. Review the inner wheel surfaces separately.");
              }
            }
            const materialSlot = tire?.slot ?? (sideImages.includes(0) ? 0 : undefined);
            if (materialSlot !== undefined && revision !== null) {
              const photo = orderedReferences[materialSlot];
              setAnalysisStatus(l("正在按侧图核对几何分区的颜色…", "Matching photo colors to geometric regions…"));
              const patches = await readPhotoMaterials(tab, revision, photo.pixels).catch(() => []);
              if (!stillCurrent()) return;
              const withPanels = bindPhotoMaterials(candidates, patches, materialSlot, frame.semantic.parts, language === "zh");
              if (withPanels.length > candidates.length) {
                candidates = withPanels;
                analysisNote = [analysisNote, l(`已根据 ${photo.name} 中的颜色和几何边界补充饰面候选。`,
                  `Panel candidates follow colors in ${photo.name} and geometric boundaries.`)].filter(Boolean).join(" ");
              }
            }
          }
          if (needsReview) analysisNote = [analysisNote, l(
            "斜侧图上的局部轮廓尚未对齐，请先点「修边」核对，再勾选。",
            "Check the outline from the oblique photo with Edit outline before selecting it.",
          )].filter(Boolean).join(" ");
        }
        const rejected = result.rejected + result.regions.length - grounded.length;
        const retainedFaces = new Set(retained.flatMap(candidate => candidate.faceIndices));
        const additions = retained.length ? candidates
          .filter(candidate => candidate.accepted && (candidate.contour.length > 0 ||
             !candidate.faceIndices.some(face => retainedFaces.has(face))))
          .map(candidate => ({ ...candidate, id: `${request}-${candidate.id}` })) : candidates;
        const combined = [...retained, ...additions];
        if (bike && bodyFit && !retained.length && assemblyMesh && labels && bound?.authoredAssembly && source) {
          const split = partitionSemanticCandidates(combined);
          const preview = geometryPreview(split, labels, bound.authoredAssembly, language === "zh", bodyFit);
          if (preview) {
            setAnalysisStatus(l("正在沿车身折线核对材质…", "Checking materials along fairing creases…"));
            const finishes = await requestReferenceBand<ReturnType<typeof motorcycleMaterials>>(
              () => new Worker(new URL("./band.worker.ts", import.meta.url), {type:"module"}),
              {mode:"materials", args:[{vertices:assemblyMesh.vertices,faces:assemblyMesh.faces},preview.groups,
                split.map(({color}) => ({color})),source.pixels,language === "zh",bound.authoredAssembly,
                sourceSlots.filter(i => orderedReferences[i].view === "back").map(i => orderedReferences[i].pixels)]},
              stillCurrent,
            );
            if (!stillCurrent()) return;
            setInitialBike({items:combined,finishes});
          }
        }
        const earlierParts = previousView?.semantic?.parts;
        setView(earlierParts ? { ...frame, semantic: {
          ...frame.semantic, parts: new Map([...earlierParts, ...frame.semantic.parts]),
        } } : frame);
        if (!retained.length || additions.length) {
          setSemanticSubject({ subject: result.subject, category: result.category });
        }
        if (labels === null) {
          analysisNote = [analysisNote, l("CYM 几何分区不可用，仅显示语义候选。",
            "Geometry unavailable. Showing semantic candidates only.")].filter(Boolean).join(" ");
        }
        if (!retained.length) {
          geometry.setLabels(labels ?? undefined, bodyFit);
          geometrySources.current = sourceSlots;
        }
        setSemanticItems(combined);
        setSemanticActive(additions[0]?.id ?? retained[0]?.id ?? "");
        setNote([analysisNote, reflected > 0
          ? l(`已跳过 ${reflected} 张左右镜像参考图。`, `Skipped ${reflected} mirrored reference images.`) : "",
        rejected > 0
          ? l(`已略过 ${rejected} 个无法核对的候选。`, `Skipped ${rejected} unverified suggestions.`)
          : ""].filter(Boolean).join(" "));
        const count = combined.filter(c => c.accepted).length;
        if (retained.length && !additions.length) setNote(l("当前视角没有新增候选。", "This view added no new candidates."));
        if (!count) setError(l("没有匹配到可用的白模分区。可以旋转白模或填写想找的部位。",
          "No matching model regions. Reorient the model or specify which parts to find."));
        else setVisionResult({ count, seconds: Math.round((performance.now() - startedAt) / 1000) });
        return;
      }
      const eyesPromise = ai
        ? invoke<EyeEvidence[]>("detect_eye_regions_auto", { tabId: tab }).catch(() => [])
        : Promise.resolve([]);
      const result = ai
        ? await analyzeVision(
            config,
            references,
            frame.image,
          )
        : extractLocalPatches(source.pixels);
      if (request !== serial.current) return;
      setAnalysisStatus(l("正在计算模型表面分区…", "Mapping patches onto the model…"));
      await afterPaint();
      if (request !== serial.current) return;
      const eyes = await eyesPromise;
      if (request !== serial.current) return;
      const patches = ai ? refineVisionOutlines(result.patches, source.pixels) : result.patches;
      const seeded = seedCandidates(patches, eyes, frame, !ai);
      const mapped = selectCandidates(placePair(seeded, aspect), frame);
      const placed = ai ? await fitInitialMarkings(mapped, frame, aspect, () => request === serial.current) : mapped;
      if (request !== serial.current) return;
      setView(frame);
      setItems(placed);
      setActive(
        (
          placed.find((c) => c.accepted && !c.contour.length) ??
          placed.find((c) => c.accepted)
        )?.source.side ?? "left",
      );
      setEdit(placed.some((c) => c.accepted));
      const needsGeometryCheck = ai && placed.some(c => c.accepted && c.source.targetAnchor && !c.target);
      setNote(needsGeometryCheck
        ? l("眼位与白模表面特征不吻合。请在白模上点选待定位的眼球中心。",
            "The predicted eye positions disagree with the model surface. Pick the unresolved eye centres.")
        : result.message);
      const proposedCount = placed.filter((c) => c.accepted).length;
      if (ai && proposedCount > 0) {
        setVisionResult({ count: proposedCount, seconds: Math.round((performance.now() - startedAt) / 1000) });
      }
      if (!placed.some((c) => c.accepted))
        setError(
          l(
            "参考图没有可用的眼圈轮廓，请换一张近正面图。",
            "No usable patch outline. Choose a clearer frontal image.",
          ),
        );
    } catch (e) {
      if (request === serial.current) {
        const message = String(e);
        setError(ai && /HTTP (401|403)\b/.test(message)
          ? l("视觉服务拒绝了请求，请在右上角检查 API 密钥和模型权限。", "The vision provider rejected the request. Check the API key and model access in Vision providers.") + " " + message
          : ai && /vision request timed out/i.test(message)
            ? isSemantic
              ? l("视觉服务响应超时，可以重试。", "The vision request timed out. You can retry.")
              : l("视觉服务响应超时。可以重试，或改用本地提取。", "The vision request timed out. Retry or extract contours locally.")
            : message);
      }
    } finally {
      visionAction.finish(config);
      if (request === serial.current) {
        preserveOnStop.current = false;
        setBusy(false);
      }
    }
  }
  async function classifyGeometry() {
    if (visionAction.running) return;
    if (busy || saving || !viewport.current || !bound || !geometry.eligible.length) return;
    if (!providerConfigured) { setProviderOpen(true); return; }
    const request = ++serial.current;
    const current = () => live.current && request === serial.current;
    const slots = geometrySources.current;
    preserveOnStop.current = true;
    setBusy(true);
    setError("");
    setPickParts(false);
    setEdit(false);
    geometry.setPicking(false);
    setVisionStartedAt(performance.now());
    setAnalysisStatus(l("正在为可见几何区编号…", "Numbering visible geometry regions…"));
    const config = visionAction.start(providerConfig);
    try {
      await afterPaint();
      if (!current()) return;
      const frame = await viewport.current.capture("geometry", current);
      const { targetDataUrl, regionIds, byId, visible } = await geometryAtlas(frame, geometry.eligible, current);
      if (!current()) return;
      if (!regionIds.length) {
        setError(l("当前视角没有足够大的可见分区，请旋转或放大模型。",
          "No region is large enough to label. Rotate or zoom in."));
        return;
      }
      setAnalysisStatus(l(`AI 正在核对 ${regionIds.length} 个几何区…`, `Checking ${regionIds.length} geometry regions…`));
      const pairs = adjacentRegions(byId, geometry.eligible, bound.mesh.faces, bound.mesh.vertices.length / 3);
      const byKey = new Map(geometry.eligible.map(group => [group.id, group.faceIndices]));
      const numberedFaces = new Map(Array.from(byId, ([id, key]) => [id, byKey.get(key) ?? []]));
      const registration = visible && semanticSubject && isMotorcycle(semanticSubject)
        ? axleRegistration(visible, orderedReferences, slots, id => frame.lateralSpan?.(numberedFaces.get(id) ?? [])) : undefined;
      const reply = await invoke<Parameters<typeof bindClasses>[0]>("classify_geometry_regions", {
        config, language, targetDataUrl, regionIds, adjacentPairs: pairs, axleHints: registration?.hints,
        regionBounds: visible && regionBounds(visible),
        references: slots.map(i => ({ dataUrl: orderedReferences[i].url, view: orderedReferences[i].view })),
      });
      if (!current()) return;
      const matches = new Map<number, ReturnType<typeof matchEvidence>>();
      const ends = new Map<number, ReturnType<typeof visibleEnd> | undefined>();
      const accepts = (c: GeometryClass) => {
        if (registration && !registration.matches(c)) return false;
        if (assemblyMesh && !matchesGearLocation(assemblyMesh, geometry.eligible, c.name, c.members[0].faceIndices))
          return false;
        const i = c.evidence.image - 1;
        const end = registration?.endDirection(i);
        let target = visible;
        if (end !== undefined && visible) {
          if (!ends.has(end)) {
            const hits = frame.endFaces?.(end, visible.columns);
            ends.set(end, hits && visibleEnd(hits, visible.columns, numberedFaces));
          }
          target = ends.get(end);
          if (!target?.numbers.includes(c.numbers[0])) return false;
        }
        if (target && !matches.has(i))
          matches.set(i, matchEvidence(target, orderedReferences[i].pixels, end !== undefined));
        return matches.get(i)?.(c) ?? (end === undefined ? true : "unverified" as const);
      };
      const candidates = bindClasses(reply, byId, geometry.eligible, slots)
        .map(group => registration?.correct(group, language === "zh") ?? group)
        .map(group => assemblyMesh && rimFit?.prior
          ? correctTail(assemblyMesh, rimFit.prior, geometry.eligible, group, language === "zh") : group);
      const { names, conflicts } = reviewViews(candidates, orderedReferences, accepts, viewHistory, slots);
      const classes = pairClasses(names, reply.merges, pairs, (a,b) => {
        // Historical observations may flag a name conflict, never erase a seam.
        if (slots.length > 1 && (!a.other || a.other.previous || !b.other || b.other.previous)) return false;
        return !!matches.get(a.evidence.image - 1)?.supportsMerge(a,b) && shallowSeam(bound.mesh, a,b);
      });
      if (!classes.length && !conflicts.length) {
        setError(l("当前视角没有可靠匹配，已保留原分区。", "No reliable match. Kept the current regions."));
        return;
      }
      geometry.setClassification({ classes, conflicts, guide: targetDataUrl });
    } catch (err) {
      if (current()) setError(l("归类失败，已保留原分区。", "Grouping failed. Kept the current regions. ") + String(err));
    } finally {
      visionAction.finish(config);
      if (current()) {
        preserveOnStop.current = false;
        setVisionStartedAt(undefined);
        setBusy(false);
      }
    }
  }
  async function changeHubRatio(ratio: number) {
    if (busy || saving || !rimFit || !assemblyMesh || !bound?.authoredAssembly || !view?.semantic) return;
    const request = ++serial.current;
    const active = () => request === serial.current && live.current;
    const { tire, original } = rimFit;
    const ranges = bound.authoredAssembly;
    setBusy(true);
    setError("");
    setAnalysisStatus(l("OpenSCAD 正在重算轮辋内边界…", "Recomputing the inner rim with OpenSCAD…"));
    try {
      const mesh = { vertices: assemblyMesh.vertices, faces: assemblyMesh.faces };
      let next: SemanticCandidate[] | null;
      if (rimFit.prior) {
        const prior = ratio === 50 ? rimFit.prior : await requestReferenceBand<WheelPrior[]>(
          () => new Worker(new URL("./band.worker.ts", import.meta.url), { type: "module" }),
          { mode: "wheels", mesh, ranges, photo: tire, hubRatio: ratio / 100 }, active);
        next = prior && bindWheelPrior(original, prior, language === "zh", tire);
      } else {
        const band = rimFit.tire;
        const rimFaces = ratio === 50 ? band.rimFaces : await requestReferenceBand<number[]>(
          () => new Worker(new URL("./band.worker.ts", import.meta.url), { type: "module" }),
          { mode: "rim-mask", mesh, ranges, inner: band.inner, spacing: band.spacing, hubRatio: ratio / 100 }, active);
        next = rimFaces && bindTireBands(original, { ...band, rimFaces }, ranges, view.semantic.parts, language === "zh");
        if (!next?.some(c => c.id === "paired-rims")) next = null;
      }
      if (!active()) return;
      if (!next) {
        setError(l("未能拟合轮辋，已保留原选区。", "Could not fit rims. Previous selection kept."));
        return;
      }
      // Refresh only the derived wheel patches. Keep edited contours, paint and all checkbox choices.
      if (rimFit.prior) {
        setSemanticItems(items => refreshWheelPrior(items, next));
      } else {
        const updates = new Map(next.filter(c => c.geometryRelief && !original.includes(c)).map(c => [c.id, c.faceIndices]));
        setSemanticItems(items => items.map(c => updates.has(c.id) ? { ...c, faceIndices: updates.get(c.id)! } : c));
      }
      setRimFit({ ...rimFit, ratio });
    } finally {
      if (active()) setBusy(false);
    }
  }
  function locate(p: Point) {
    if (!view || !chosen || !validSource(chosen.source) || saving) return;
    if (view.pickFace(p) === null) {
      setError(l("请点在白模的可见表面。", "Pick a visible model surface."));
      return;
    }
    if (edgePick && chosen.target) {
      if (!inside(p, chosen.contour)) {
        setError(
          l(
            "请在眼圈轮廓内点选眼球边缘。",
            "Pick the eyeball rim inside the patch.",
          ),
        );
        return;
      }
      const inner = circle(
        chosen.target,
        Math.hypot(p[0] - chosen.target[0], p[1] - chosen.target[1]),
      );
      const excluded = new Set<number>();
      setItems(
        items.map((c) =>
          c !== chosen
            ? c
            : {
                ...c,
                inner,
                includeGlobe: false,
                excluded,
                faceIndices: view.select(c.contour, excluded, c.target, inner),
              },
        ),
      );
      setEdgePick(false);
      setError("");
      return;
    }
    if (pairPending && accepted.some((item) => item !== chosen && item.target &&
      Math.hypot(item.target[0] - p[0], item.target[1] - p[1]) < 0.025)) {
      setError(l("两眼位置太近，请点选另一侧眼球的中心。", "These eye markers are too close. Pick the other eye centre."));
      return;
    }
    let next = items.map((c) =>
      c !== chosen
        ? c
        : c.target && !pairPending
          ? placeWithTip(c, p, aspect)
          : { ...c, target: p },
    );
    next = placePair(next, aspect);
    setItems(selectCandidates(next, view));
    setError("");
    const needsAnchor = next.find((c) => c.accepted && !c.target);
    if (needsAnchor) setActive(needsAnchor.source.side);
  }
  function change(side: Side, contour: Point[], delta: Point) {
    if (!view || saving) return;
    if (
      !isSimple(contour) ||
      contour.some(([x, y]) => x < 0 || x > 1 || y < 0 || y > 1)
    ) {
      setError(
        l(
          "轮廓有交叉或超出视图，请缩小调整幅度。",
          "The contour crosses itself or leaves the view. Try a smaller edit.",
        ),
      );
      return;
    }
    setItems(
      items.map((c) => {
        if (c.source.side !== side) return c;
        const target: Point | null = c.target
          ? [c.target[0] + delta[0], c.target[1] + delta[1]]
          : null;
        const inner = c.inner.map(
          ([x, y]): Point => [x + delta[0], y + delta[1]],
        );
        const excluded = delta[0] || delta[1] ? new Set<number>() : c.excluded;
        return {
          ...c,
          contour,
          target,
          inner,
          excluded,
          faceIndices: view.select(contour, excluded, target, inner, c.includeGlobe),
        };
      }),
    );
    setError("");
  }
  function pickSemanticPart(face: number) {
    const target = view?.semantic;
    const region = semanticChosen;
    if (!target || !region || region.contour.length || !pickParts || saving || busy) return;
    const part = Array.from(target.parts).find(([, faces]) => faces.includes(face));
    if (!part) {
      setError(l("这个表面没有可选的零件编号。", "This surface has no selectable part number."));
      return;
    }
    const ids = region.partIds.includes(part[0])
      ? region.partIds.filter(id => id !== part[0])
      : [...region.partIds, part[0]];
    const faceIndices = wholePartFaces(target.parts, ids);
    setSemanticItems(list => list.map(c => c.id === region.id
      ? { ...c, partIds: ids, faceIndices, accepted: faceIndices.length > 0 } : c));
    setError("");
  }

  async function changeSemanticOutline(id: string, contour: Point[], delta: Point) {
    const target = view?.semantic;
    const region = semanticItems.find(c => c.id === id);
    if (!target || !region?.anchor || saving || busy) return;
    const anchor: Point = [region.anchor[0] + delta[0], region.anchor[1] + delta[1]];
    if (!isSimple(contour) || contour.some(p => p.some(n => n < 0 || n > 1)) || !inside(anchor, contour)) {
      setError(l("请让边界留在视图内，并保留选区中心。", "Keep the outline inside the view and around its centre."));
      return;
    }
    const request = ++serial.current;
    const stillCurrent = () => request === serial.current;
    setBusy(true);
    setVisionStartedAt(undefined);
    setAnalysisStatus(l("正在更新表面选区…", "Updating the surface selection…"));
    try {
      await afterPaint();
      if (!stillCurrent()) return;
      const faceIndices = await target.selectContour(contour, anchor, region.partIds, stillCurrent);
      if (!stillCurrent()) return;
      if (!faceIndices.length) {
        setError(l("调整后没有匹配到面片，已保留原边界。", "The edit found no matching faces. The previous outline was kept."));
        return;
      }
      setSemanticItems(list => list.map(c => c.id === id ? { ...c, contour, anchor, faceIndices, accepted: true } : c));
      setError("");
    } catch (e) {
      if (stillCurrent()) setError(String(e));
    } finally {
      if (stillCurrent()) setBusy(false);
    }
  }
  const name = (s: Side) =>
    s === "left"
      ? l("左眼圈", "Left eye patch")
      : l("右眼圈", "Right eye patch");
  async function apply() {
    if (!ready || applying.current || busy) return;
    applying.current = true;
    setSaving(true);
    setError("");
    try {
      await afterPaint();
      const dto = decodeMeshResponse(
        await invoke<ArrayBuffer | MeshData>("apply_reference_regions", {
          tabId: tab,
          revision,
          regions: selected,
        }),
      );
      if (!dto || dto.tabId !== tab) throw Error("Unexpected reference plate");
      const state = useAppStore.getState();
      if (state.activeTabId === tab) {
        state.setMeshData({ ...dto, bbox: bound!.mesh.bbox }, true);
        useAppStore.setState({ segmentView: true });
      }
      onClose();
    } catch (e) {
      if (live.current) setError(String(e));
    } finally {
      applying.current = false;
      if (live.current) setSaving(false);
    }
  }
  const placing = !isSemantic && !!chosen?.accepted && !chosen.contour.length;
  const eyeSide = active === "left"
    ? l("画面右侧", "right of the image")
    : l("画面左侧", "left of the image");
  const needsCentre = placing && (!chosen?.target || pairPending);
  const remaining = accepted.filter((item) => !item.target).length;
  const placementStep = needsCentre
    ? l("点选眼球中心（" + eyeSide + "）", "Pick the eye centre (" + eyeSide + ")")
    : l("点选眼圈外缘，确定大小和方向", "Pick the patch edge to set size and direction");
  const hints = edgePick
    ? l(
        "点选眼球边缘，预览中将扣除眼球。",
        "Pick the eyeball rim to leave it outside the selected region.",
      )
    : placing
      ? placementStep
      : l(
          "拖动色块移动眼圈，拖动轮廓点调整局部边界。",
          "Drag a patch to move it, or drag a vertex to edit its outline.",
        );
  return (
    <dialog
      ref={dialog}
      className="projection-dialog reference-dialog"
      aria-modal="true"
      aria-labelledby="reference-title"
      onKeyDown={(e) => e.stopPropagation()}
      onCancel={(e) => {
        e.preventDefault();
        if (providerOpen) closeProvider();
        else if (wallLock) cancelWallLock();
        else if (!applying.current) onClose();
      }}
    >
      <header>
        <h2 id="reference-title">
          {l("参考图辅助分区", "Reference-guided regions")}
        </h2>
        <button ref={providerButton} type="button" className="cym-btn reference-provider-button"
          aria-expanded={providerOpen} aria-controls="reference-provider-panel"
          aria-label={providerOpen ? l("返回分区，收起视觉服务", "Back to regions, close Vision providers") : undefined}
          onClick={() => providerOpen ? closeProvider() : setProviderOpen(true)}
          disabled={loading || saving || busy || !!wallLock}
        >
          {providerOpen ? l("← 返回分区", "← Back to regions") : l("⚙ 视觉服务", "⚙ Vision providers")}
          {writeError && !providerWrite && !providerOpen && " ⚠"}
        </button>
        {providerOpen && (
          <section id="reference-provider-panel" className="reference-provider-panel"
            ref={providerPanel} tabIndex={-1} role="region"
            aria-labelledby="reference-provider-heading">
            {writeError && !providerWrite && <small role="alert">{writeError}</small>}
            <VisionSettings
              key={providerId}
              providerId={providerId}
              onProvider={(id) => {
                updateProvider(id, loadProvider(id));
              }}
              config={providerConfig}
              verified={verified}
              onVerify={setVerified}
              onSave={loadingProvider || (providerError && !providerConfig.apiKey) ? undefined
                : () => writeProvider(false)}
              onRemove={() => writeProvider(true)}
              onChange={(next) => updateProvider(providerId, next)}
              disabled={!!providerWrite || loadingProvider || loading || busy || saving || !!wallLock}
            />
            {providerWrite && <ReferenceProgress label={l("正在更新视觉服务配置…", "Updating provider configuration…")} />}
            {loadingProvider && !providerWrite && <ReferenceProgress label={l("正在读取视觉服务配置…", "Reading provider configuration…")} />}
            {providerError && <>
              <small role="alert">{providerError}</small>
              <button type="button" className="cym-btn" disabled={!!providerWrite || loadingProvider || !!providerConfig.apiKey}
                onClick={() => setReloadProvider(value => value + 1)}>
                {l("重新读取密钥", "Retry loading key")}
              </button>
            </>}
          </section>
        )}
      </header>
      <div className="projection-body reference-body">
        <section className="projection-scene">
          <div className="projection-bar">
            <strong>
              {edit
                ? isSemantic ? l("语义分区修边", "Edit semantic outlines") : l("眼圈定位与修边", "Patch placement")
                : l("模型预览", "Model preview")}
            </strong>
            {isSemantic && bound?.authoredAssembly && (
              <button className="cym-btn" type="button" onClick={() => toggleAssemblyView()}
                disabled={busy || saving || !!wallLock} aria-pressed={!!assemblyMesh}>
                {assemblyMesh ? l("返回打印盘", "Back to print layout") : l("查看装配位置", "Show assembly placement")}
              </button>
            )}
            {isSemantic && !assemblyMesh && bound?.authoredAssembly && bound.authoredAssembly.length > 1 &&
              bound.authoredAssembly.every(placement => placement.toObjectSpace) && (
              <button className="cym-btn" type="button" disabled={busy || saving}
                onClick={() => toggleAssemblyView(true)}
                title={l("按 3MF 内各零件的原始坐标预览，请核对位置后再识别。", "Preview source object coordinates and check the placement before recognition.")}>
                {l("试看零件原位", "Preview source positions")}
              </button>
            )}
            {!showMaterials && view && hasCandidates && (!isSemantic || semanticItems.some(c => c.contour.length > 0)) && (
              <button
                className="cym-btn"
                disabled={saving || !!wallLock}
                onClick={() => { setEdit(!edit); setPickParts(false); }}
              >
                {edit
                  ? l("查看实际分区 · 旋转", "Inspect selected faces · orbit")
                  : l("返回修边", "Edit outlines")}
              </button>
            )}
          </div>
          <div className="reference-stage">
            {edit && placing && (
              <div className="reference-placement-prompt" role="status">
                <strong>{name(active)} · {placementStep}</strong>
                {needsCentre && remaining > 0 && (
                  <small>{l("还需点选 " + remaining + " 个眼位", remaining + " eye position(s) to pick")}</small>
                )}
              </div>
            )}
            <div
              className="reference-model"
              style={{ visibility: edit ? "hidden" : "visible" }}
            >
              {bound && (
                <ReferenceViewport
                  ref={viewport}
                  mesh={assemblyMesh ?? bound.mesh}
                  editableFaceCount={assemblyMesh ? bound.mesh.faceCount : undefined}
                  hidden={hidden}
                  axes={axes}
                  orbit={!busy && !saving && !wallLock}
                  regions={highlights}
                  onLockedPick={wallLock ? pickManualWall : undefined}
                  onPick={isSemantic && pickParts ? pickSemanticPart
                    : geometry.picking && !busy && !saving ? geometry.pick : undefined}
                  onError={setViewError}
                />
              )}
            </div>
            {wallLock && (
              <div className="reference-wall-marker-layer">
                <button type="button" className="reference-wall-marker"
                  aria-label={l("选中高亮左内壁", "Select highlighted left inner wall")}
                  style={{ left: `${wallLock.preview.proposal.point[0] * 100}%`, top: `${wallLock.preview.proposal.point[1] * 100}%` }}
                  onClick={() => pickManualWall(wallLock.preview.proposal.point)} />
              </div>
            )}
            {edit && view && isSemantic && (
              <ContourEditor
                image={view.image}
                items={semanticItems.filter(c => c.contour.length > 0).map(c => ({
                  id: c.id, accepted: c.accepted || c.id === semanticActive, contour: c.contour,
                  target: c.anchor, color: semanticHighlight(Number(c.id)),
                }))}
                active={semanticActive}
                onActive={setSemanticActive}
                onPlace={() => {}}
                onChange={(id, contour, delta) => void changeSemanticOutline(id, contour, delta)}
                disabled={saving || busy}
                label={l("语义分区边界编辑", "Semantic region contour editor")}
                edgePick={false}
              />
            )}
            {edit && view && !isSemantic && (
              <ContourEditor
                image={view.image}
                items={items.map(c => ({ ...c, id: c.source.side, color: sideColor(c.source.side) }))}
                active={active}
                onActive={setActive}
                onPlace={locate}
                onChange={change}
                disabled={saving}
                label={l("眼圈位置与边界编辑", "Eye patch contour editor")}
                edgePick={edgePick}
                picking={placing || edgePick}
              />
            )}
          </div>
          <small>
            {wallLock
              ? l("已锁定当前视角。点选高亮的左内壁，或取消点选后旋转。", "View locked. Pick the highlighted left inner wall, or cancel picking to rotate.")
              : isSemantic && pickParts && semanticChosen
              ? semanticChosen.name + " · " + l("点选白模零件可增减选区。", "Click a model part to include or remove it.")
              : edit
              ? isSemantic ? l("拖动色块移动轮廓，也可拖动轮廓点。", "Drag an outline to move it, or drag its handles.") : name(active) + " · " + hints
              : view || wall || geometry.local
                ? l(
                    "高亮面片即将写入分区。拖动旋转检查边缘与背面。",
                    "Highlighted faces are the exact selection. Orbit to inspect edges and the back.",
                  )
                : isSemantic
                ? l("转动白模，让想识别的部位可见。", "Orient the model so the parts you want are visible.")
                : l("将白模转到近正面，再分析参考图。", "Orient the unpainted model near frontal before analysis.")}
          </small>
        </section>
        <fieldset className="projection-settings" disabled={saving}>
          <label className="reference-semantic-input">
            {l("分区模式", "Segmentation mode")}
            <select disabled={busy} value={mode} onChange={e => {
              clearResult();
              setMode(e.target.value === "panda" ? "panda" : "semantic");
            }}>
              <option value="semantic">{l("通用语义分区", "Semantic regions")}</option>
              <option value="panda">{l("熊猫眼圈", "Panda eye patches")}</option>
            </select>
          </label>
          {isSemantic && !wall && !wallLock && <>
            <button className="cym-btn" type="button"
              disabled={!bound || busy || loading || providerOpen || !!hidden.size || !!viewError}
              onClick={() => void previewLocalGeometry()}>
              {l("仅用白模分区", "Segment mesh locally")}
            </button>
            <small>{hidden.size
              ? l("请先显示所有隐藏分区。", "Show all hidden regions first.")
              : l("无需参考图或 AI。可旋转预览，点选增减分区后确认。",
                "No photos or AI required. Rotate and pick regions before confirming.")}</small>
          </>}
          {geometry.local && !geometry.white && <>
            <button type="button" className="cym-btn"
              disabled={!!providerWrite || busy || loading || providerOpen || !!viewError}
              onClick={() => providerConfigured ? void inspectMesh() : setProviderOpen(true)}>
              {providerConfigured ? l("用 AI 多视角识别白模", "Identify mesh parts with AI") :
                l("配置白模识别服务", "Configure mesh recognition")}
            </button>
            {providerConfigured && <small style={{overflowWrap:"anywhere"}}>
              {l("发送白模与局部视图、编号、相对尺寸、共边、支撑截面、人物连接路径和局部折角。不发送参考图或网格文件。最多分析 3 轮，兼容性重试可能增加请求次数。服务地址 ",
                "Sends renders, IDs, normalized bounds, seams, support sections, possible limb connections and local bend angles. No photos or mesh files. Up to 3 rounds. Compatibility retries may add requests. Destination ")}
              {destination}
            </small>}
          </>}
          <ReferenceImages
            images={sources}
            primary={source?.id}
            semantic={isSemantic}
            disabled={saving || loading}
            zh={language === "zh"}
            onAdd={(files) => void addImages(files)}
            onPrimary={(id) => {
              clearResult(true);
              setPrimary(id);
            }}
            onView={(id, view: ReferenceView) => {
              clearResult(true);
              setSources((previous) => previous.map((item) =>
                item.id === id ? { ...item, view } : item,
              ));
            }}
            onRemove={(id) => {
              clearResult(true);
              setSources((previous) => previous.filter((item) => item.id !== id));
              if (id === primary) setPrimary(undefined);
            }}
          />
          {isSemantic && showPhotoTools && (
            <label className="reference-semantic-input">
              {l("想识别的部位（可选）", "Parts to look for")}
              <input disabled={busy} value={focus} maxLength={240}
                placeholder={l("例如：盒盖、面罩、前后轮", "e.g. lid, faceplate, wheels")}
                onChange={e => {
                  clearResult();
                  setFocus(e.target.value);
                }} />
            </label>
          )}
          {providerEndpointReady && (showPhotoTools || needsHttpPermission) && (
            <small>
              {needsHttpPermission
                ? l("当前端点是 HTTP，请在视觉服务中勾选「允许此端点使用 HTTP」。", "Enable HTTP for this endpoint in Vision providers.")
                : l("AI 分析会将参考图和白模视图发送至", "AI analysis sends the images and model view to") + " " + destination}
            </small>
          )}
          {showPhotoTools && <button
            className="cym-btn"
            disabled={!!providerWrite || loading || providerOpen || busy || !!wallLock ||
              (providerConfigured && (!source || revision === null || !!viewError))}
            onClick={() => providerConfigured ? void analyze(true) : setProviderOpen(true)}
          >
            {providerConfigured
              ? isSemantic
                ? l("建议语义分区", "Suggest semantic regions")
                : l("用视觉 AI 建议眼圈", "Suggest with vision AI")
              : l("配置视觉服务", "Set up vision provider")}
          </button>}
          {providerConfigured && showPhotoTools && isSemantic && !assemblyMesh && !hidden.size && !focus.trim() && !wall && (
            <>
              <button type="button" className="cym-btn"
                disabled={loading || providerOpen || busy || !!wallLock || !source || revision === null || !!viewError}
                onClick={() => void analyze(true, "figure")}>
                {l("AI 人物分区（实验）", "AI figure regions (experimental)")}
              </button>
              <label className="reference-semantic-choice">
                {l("人物范围", "Figure extent")}
                <select value={figureScope} disabled={busy || saving}
                  onChange={e => { clearResult(true); setFigureScope(e.target.value as FigureScope); }}>
                  <option value="auto">{l("自动判断", "Automatic")}</option>
                  <option value="whole">{l("全身", "Full figure")}</option>
                  {Object.entries(figureExtents).map(([key, item]) =>
                    <option key={key} value={key}>{item.name[language === "zh" ? 0 : 1]}</option>)}
                </select>
              </label>
              <label className="reference-semantic-choice">
                <input type="checkbox" checked={hierarchical} disabled={busy || saving}
                  onChange={e => setHierarchical(e.target.checked)} />
                {l("人物层级识别（最多 3 轮）", "Hierarchical figure recognition (up to 3 rounds)")}
              </label>
            </>
          )}
          {providerConfigured && showPhotoTools && isSemantic && !assemblyMesh && !hidden.size && !focus.trim() && !wall && (
            <button type="button" className="cym-btn"
              disabled={loading || providerOpen || busy || !!wallLock || !source || revision === null || !!viewError}
              onClick={() => void analyze(true, "structure")}>
              {l("AI 初筛独立件与底座", "Check parts and base with AI")}
            </button>
          )}
          {providerConfigured && showPhotoTools && isSemantic && focus.trim() && (
            <button type="button" className="cym-btn"
              disabled={loading || providerOpen || busy || !!wallLock || !source || revision === null || !!viewError}
              onClick={() => void analyze(true, "relief")}>
              {l("建议浮雕与凹槽分区", "Suggest relief surfaces")}
            </button>
          )}
          {providerConfigured && canAppendView && (
            <button type="button" className="cym-btn"
              disabled={loading || providerOpen || busy || !!wallLock || !source || revision === null || !!viewError}
              onClick={() => void analyze(true, "append")}>
              {l("追加当前视角建议", "Add suggestions from this view")}
            </button>
          )}
          {canLocateWall && (
            <button type="button" className="cym-btn" disabled={busy || loading || providerOpen || !!viewError}
              onClick={() => wallLock ? cancelWallLock() : void locateManualWall()}>
              {wallLock ? l("取消左壁点选", "Cancel left wall picking") :
                wall ? l("追加当前视角的左内壁", "Add visible left wall from this view") :
                l("在白模上定位左内壁", "Locate left inner wall on model")}
            </button>
          )}
          {!isSemantic && (
            <button
              className="cym-btn"
              disabled={!source || loading || providerOpen || busy || revision === null || !!viewError}
              onClick={() => void analyze(false)}
            >
              {l("本地提取暗色轮廓", "Extract dark contours locally")}
            </button>
          )}
          {loading && <ReferenceProgress label={l("正在载入参考图…", "Loading references…")} />}
          {busy && (
            <div className="reference-analysis-actions">
              <ReferenceProgress
                label={analysisStatus}
                startedAt={visionStartedAt}
                formatElapsed={(seconds) => l(`已用 ${seconds} 秒`, `Elapsed ${seconds} seconds`)}
              />
              {visionStartedAt !== undefined && (
                <button type="button" className="cym-btn" onClick={() => {
                  visionAction.stop();
                  if (preserveOnStop.current) {
                    serial.current++;
                    preserveOnStop.current = false;
                    setBusy(false);
                    setVisionStartedAt(undefined);
                  } else {
                    clearResult(true);
                  }
                  setNote(isSemantic ? l("已停止等待，可以重试。", "Stopped waiting. You can retry.")
                    : l("已停止等待。可以重试 AI，或改用本地提取。", "Stopped waiting. Retry AI or extract contours locally."));
                }}>
                  {l("停止等待", "Stop waiting")}
                </button>
              )}
            </div>
          )}
          {saving && <ReferenceProgress label={l("正在写入分区…", "Applying regions…")} />}
          {visionResult && (
            <div className="reference-result-summary" role="status">
              {isSemantic ? l(
                `AI 已匹配 ${visionResult.count} 个语义候选 · 用时 ${visionResult.seconds} 秒`,
                `AI matched ${visionResult.count} semantic candidates · ${visionResult.seconds} seconds`,
              ) : l(
                `AI 已生成 ${visionResult.count} 个眼圈候选 · 用时 ${visionResult.seconds} 秒`,
                `AI found ${visionResult.count} eye patch candidates · ${visionResult.seconds} seconds`,
              )}
            </div>
          )}
          {materials && <fieldset className="reference-geometry-review" disabled={busy || saving}>
            <label><input type="checkbox" checked={byMaterial} onChange={e => {
              setByMaterial(e.target.checked);
              geometry.setPicking(false);
              setEdit(false);
              setPickParts(false);
            }} /> {l("按材质分区", "Group by material")}</label>
            {byMaterial && <>
              <small>{l("按主图配色和越野车模板估计，含背面和待确认区。同色跨零件合并，取消勾选可按部件检查。仅生成分区。",
                "Estimated from the primary photo and dirt bike template, including hidden sides and pending patches. Groups span parts. Turn off to inspect individual parts. No paint applied.")}</small>
              {materials.map(m => <label key={m.color} className="reference-semantic-choice">
                <input type="checkbox" checked={!excluded.includes(m.color)} onChange={e =>
                  setExcluded(e.target.checked ? excluded.filter(c => c !== m.color) : [...excluded, m.color])} />
                <span className="reference-semantic-swatch" style={{ background: m.color }} />
                {m.name} · {m.faceIndices.length} {l("面", "faces")}
              </label>)}
            </>}
          </fieldset>}
          {!showMaterials && geometry.preview && <GeometryReview review={geometry} items={partitioned}
            references={orderedReferences} onClassify={() => void classifyGeometry()} zh={language === "zh"}
            disabled={busy || saving} onPickStart={() => { setPickParts(false); setEdit(false); }} />}
          {!showMaterials && rimFit && <label className="reference-geometry-review">
            {l("轮心留白 · OpenSCAD", "Hub clearance · OpenSCAD")}
            <select value={rimFit.ratio} disabled={busy || saving}
              onChange={e => void changeHubRatio(Number(e.target.value))}>
              {[40, 45, 50, 55, 60, 65, 70].map(r =>
                <option value={r} key={r}>{r}%{r === 50 ? l("（初始）", " (initial)") : ""}</option>)}
            </select>
            <small>{l("比例越大，轮辋选区越窄。仅调整分区。", "Higher values narrow the rim selection. Geometry stays unchanged.")}</small>
          </label>}
          {note && <small>{note}</small>}
          {placing && edit && (
            <small>{l("请在左侧白模上点选，选中后会标记眼位并切换到下一侧。", "Click the model on the left. An eye marker appears and the next side becomes active.")}</small>
          )}
          {!showMaterials && isSemantic && (
            <SemanticCandidates
              items={semanticItems}
              faceCounts={partitioned.map(item => item.faceIndices.length)}
              analysis={semanticSubject}
              active={semanticActive}
              editing={edit || pickParts}
              references={orderedReferences}
              zh={language === "zh"}
              disabled={busy || saving || !!wallLock}
              onToggle={(id, checked) => {
                if (id !== semanticActive) {
                  setEdit(false);
                  setPickParts(false);
                }
                setSemanticActive(id);
                setSemanticItems(list => list.map(c => c.id === id ? { ...c, accepted: checked } : c));
              }}
              onFigureChange={(id, part) => {
                const label = figureNames[part][language === "zh" ? 0 : 1];
                setSemanticItems(list => {
                  const names = new Set(list.filter(item => item.id !== id).map(item => item.name));
                  let name = label as string;
                  for (let i = 2; names.has(name); i++) name = label + " " + i;
                  return list.map(c => c.id === id ? {...c, name, figurePart: part} : c);
                });
              }}
              onOpposite={(id, includeOpposite) => {
                setSemanticItems(list => list.map(item => item.id === id ? { ...item, includeOpposite } : item));
              }}
              onEdit={item => {
                geometry.setPicking(false);
                setSemanticActive(item.id);
                setEdit(item.contour.length > 0);
                setPickParts(item.contour.length === 0 && !item.geometryRelief);
                setError("");
              }}
            />
          )}
          {isSemantic && wall && (
            <div className="reference-candidate">
              <label className="reference-semantic-choice">
                <input type="checkbox" checked={wall.accepted} disabled={busy || !!wallLock}
                  onChange={e => setManualWall({ ...wall, accepted: e.target.checked })} />
                <span className="reference-semantic-swatch" aria-hidden style={{ background: semanticHighlight(partitioned.length) }} />
                {manualWallName}
              </label>
              <small>{wall.faceIndices.length} {l("面", "faces")}</small>
            </div>
          )}
          {!isSemantic && items.map((c) => (
            <div key={c.source.side} className="reference-candidate">
              <label>
                <input
                  type="checkbox"
                  checked={c.accepted}
                  disabled={!validSource(c.source)}
                  onChange={(e) => {
                    const checked = e.target.checked;
                    setItems(
                      items.map((x) =>
                        x === c ? { ...c, accepted: checked } : x,
                      ),
                    );
                    if (checked) setActive(c.source.side);
                  }}
                />{" "}
                {name(c.source.side)}
              </label>
              {validSource(c.source) && (
                <button
                  className="cym-btn"
                  aria-pressed={edit && active === c.source.side}
                  disabled={!c.accepted}
                  onClick={() => {
                    setActive(c.source.side);
                    setEdgePick(false);
                    setEdit(true);
                    setError("");
                  }}
                >
                  {c.contour.length ? l("编辑", "Edit") : edit && active === c.source.side
                    ? l("请点白模", "Click the model") : l("选眼位", "Pick eye")}
                </button>
              )}
              <small>
                {!validSource(c.source)
                  ? c.source.reason || l("无可用轮廓", "No contour")
                  : !c.contour.length
                    ? c.target ? l("已选眼位", "Eye centre selected") : l("待点选眼位", "Needs eye centre")
                    : c.faceIndices.length
                      ? c.faceIndices.length + " " + l("面", "faces")
                      : l(
                          "没有可用面片，请调整边界或使用更密的网格",
                          "No faces. Adjust the outline or use a finer mesh.",
                        )}
              </small>
            </div>
          ))}
          {!isSemantic && view && chosen?.accepted && chosen.contour.length > 0 && (
            <div className="reference-tools">
              <button
                className="cym-btn"
                onClick={() => {
                  setEdgePick(!edgePick);
                  setEdit(true);
                }}
                aria-pressed={edgePick}
              >
                {l("设定眼球边缘", "Set eyeball rim")}
              </button>
              {(chosen.inner.length > 0 || chosen.excluded.size > 0) && (
                <button
                  className="cym-btn"
                  onClick={() => {
                    const excluded = new Set<number>();
                    setItems(
                      items.map((c) =>
                        c !== chosen
                          ? c
                          : {
                              ...c,
                              inner: [],
                              includeGlobe: true,
                              excluded,
                              faceIndices: view.select(
                                c.contour,
                                excluded,
                                c.target,
                                [],
                                true,
                              ),
                            },
                      ),
                    );
                    setEdgePick(false);
                  }}
                >
                  {l("包含眼球", "Include eyeball")}
                </button>
              )}
              <button
                className="cym-btn"
                onClick={() => {
                  setItems(
                    items.map((c) =>
                      c !== chosen
                        ? c
                        : {
                            ...c,
                            target: null,
                            includeGlobe: false,
                            contour: [],
                            inner: [],
                            faceIndices: [],
                            excluded: new Set<number>(),
                          },
                    ),
                  );
                  setEdgePick(false);
                  setEdit(true);
                }}
              >
                {l("重新选眼位", "Pick eye centre again")}
              </button>
            </div>
          )}
          {overlap && (
            <small role="alert">
              {isSemantic
                ? l("候选分区有重叠，请调整边界或取消其中一项。", "Candidates overlap. Adjust the boundary or deselect one.")
                : l("左右眼圈重叠，请调整边界或仅采纳一侧。", "The patches overlap. Edit the outline or accept only one side.")}
            </small>
          )}
          {(view || wall || geometry.local) && (
            <small>
              {l(
                "本次按原网格面片确认。较粗网格的边缘可能呈折线，请在实际分区中检查。",
                "The current mesh faces define the result. Inspect the exact selection on coarse meshes.",
              )}
            </small>
          )}
        </fieldset>
      </div>
      <footer>
        {(viewError || error) && <span role="alert">{viewError || error}</span>}
        <button className="cym-btn" disabled={saving} onClick={onClose}>
          {l("取消", "Cancel")}
        </button>
        <button
          className="cym-btn projection-apply"
          disabled={!ready || saving || busy}
          onClick={() => void apply()}
        >
          {saving
            ? l("正在写入…", "Applying…")
            : showMaterials ? l("确认材质分区", "Confirm material groups")
            : l("确认选中分区", "Confirm selected regions")}
        </button>
      </footer>
    </dialog>
  );
}
