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
  canStoreEndpoint,
  needsHttpOptIn,
  extractLocalPatches,
  MAX_REFERENCE_IMAGES,
  type ReferenceView,
  wasVisionVerified,
  type VisionConfig,
} from "./vision";
import { refineVisionOutlines } from "./localPatches";
import { ReferenceImages, loadReferenceImages, type ReferenceImage } from "./ReferenceImages";
import { editProvider, loadProvider, loadProviderId, restoreSavedProvider, saveProvider } from "./visionProviders";
import { afterPaint, ReferenceProgress } from "./ReferenceProgress";
import { VisionSettings } from "./VisionSettings";
import { captureReference } from "./referenceBinding";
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
import "./reference.css";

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
  const [sources, setSources] = useState<ReferenceImage[]>([]);
  const [primary, setPrimary] = useState<number>();
  const source = sources.find((item) => item.id === primary) ??
    sources.find((item) => item.view === "front") ?? sources[0];
  const [loading, setLoading] = useState(false);
  const loadingRef = useRef(false);
  const nextImageId = useRef(0);
  const [bound, setBound] = useState<Awaited<
      ReturnType<typeof captureReference>
    > | null>(null);
  const revision = bound?.revision ?? null;
  const hidden = useMemo(() => new Set(bound?.hidden ?? []), [bound]);
  const [view, setView] = useState<LockedView | null>(null),
    [items, setItems] = useState<Candidate[]>([]);
  const [active, setActive] = useState<Side>("left"),
    [edit, setEdit] = useState(false);
  const [providerOpen, setProviderOpen] = useState(false);
  const [providerId, setProviderId] = useState(loadProviderId);
  const providerButton = useRef<HTMLButtonElement>(null);
  const providerRevision = useRef(0);
  const [config, setConfig] = useState<VisionConfig>(() => loadProvider(providerId)),
    [verified, setVerified] = useState(() => wasVisionVerified(config));
  const providerEndpointReady = canStoreEndpoint(config.endpoint) && !!config.model.trim();
  const needsHttpPermission = needsHttpOptIn(config.endpoint) && !config.allowPlainHttp;
  const providerConfigured = providerEndpointReady && !needsHttpPermission;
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
  const highlights = useMemo(
    () =>
      accepted.map((c) => ({
        faceIndices: c.faceIndices,
        color: sideColor(c.source.side),
      })),
    [accepted],
  );
  const seen = new Set<number>();
  let overlap = false;
  for (const region of accepted)
    for (const face of region.faceIndices) {
      if (seen.has(face)) overlap = true;
      seen.add(face);
    }
  const ready =
    !!view &&
    revision !== null &&
    accepted.length > 0 &&
    accepted.every((c) => c.faceIndices.length > 0 && isSimple(c.contour)) &&
    !overlap &&
    activeTab === tab;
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
      el.close();
    };
  }, [tab, mesh]);
  useEffect(() => {
    if (activeTab !== tab && !applying.current) onClose();
  }, [activeTab, tab, onClose, applying]);

  useEffect(() => {
    let mounted = true;
    const revision = providerRevision.current;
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
      });
    return () => { mounted = false; };
  }, [providerId]);

  function clearResult() {
    serial.current++;
    setItems([]);
    setView(null);
    setEdit(false);
    setEdgePick(false);
    setError("");
    setNote("");
    setVisionStartedAt(undefined);
    setVisionResult(undefined);
    setBusy(false);
  }
  async function addImages(files: File[]) {
    if (!files.length || loadingRef.current) return;
    clearResult();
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
  function updateProvider(id: string, next: VisionConfig) {
    clearResult();
    providerRevision.current++;
    setProviderError("");
    editProvider(id, next);
    setProviderId(id);
    setConfig(next);
    setVerified(wasVisionVerified(next));
  }
  function closeProvider() {
    setProviderOpen(false);
    providerButton.current?.focus();
  }
  async function analyze(ai: boolean) {
    if (
      !source ||
      (ai && !providerConfigured) ||
      revision === null ||
      !viewport.current ||
      applying.current ||
      loading ||
      busy
    )
      return;
    clearResult();
    const request = serial.current;
    setBusy(true);
    const startedAt = performance.now();
    if (ai) setVisionStartedAt(startedAt);
    setAnalysisStatus(l("正在准备白模视图…", "Preparing the model view…"));
    try {
      await afterPaint();
      if (request !== serial.current) return;
      const frame = await viewport.current.capture();
      if (request !== serial.current) return;
      setAnalysisStatus(ai
        ? l("正在等待视觉模型…", "Waiting for the vision model…")
        : l("正在提取暗色轮廓…", "Extracting dark contours…"));
      if (!ai) await afterPaint();
      if (request !== serial.current) return;
      const eyesPromise = ai
        ? invoke<EyeEvidence[]>("detect_eye_regions_auto", { tabId: tab }).catch(() => [])
        : Promise.resolve([]);
      const result = ai
        ? await analyzeVision(
            config,
            [source, ...sources.filter((item) => item.id !== source.id)].map(
              ({ url, view }) => ({ dataUrl: url, view }),
            ),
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
            ? l("视觉服务响应超时。可以重试，或改用本地提取。", "The vision request timed out. Retry or extract contours locally.")
            : message);
      }
    } finally {
      if (request === serial.current) setBusy(false);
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
      const regions = accepted.map((c) => ({
        name: name(c.source.side),
        faceIndices: c.faceIndices,
      }));
      const dto = decodeMeshResponse(
        await invoke<ArrayBuffer | MeshData>("apply_reference_regions", {
          tabId: tab,
          revision,
          regions,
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
  const placing = !!chosen?.accepted && !chosen.contour.length;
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
        else if (!applying.current) onClose();
      }}
    >
      <header>
        <h2 id="reference-title">
          {l("参考图辅助分区", "Reference-guided regions")}
        </h2>
        <button ref={providerButton} type="button" className="cym-btn reference-provider-button"
          aria-expanded={providerOpen} aria-controls="reference-provider-panel"
          onClick={() => providerOpen ? closeProvider() : setProviderOpen(true)}
          disabled={saving || busy}
        >{l("⚙ 视觉服务", "⚙ Vision providers")}</button>
        {providerOpen && (
          <section id="reference-provider-panel" className="reference-provider-panel">
            <VisionSettings
              key={providerId}
              providerId={providerId}
              onProvider={(id) => {
                updateProvider(id, loadProvider(id));
              }}
              config={config}
              verified={verified}
              onVerify={setVerified}
              onSave={() => saveProvider(providerId, config)}
              onChange={(next) => updateProvider(providerId, next)}
            />
            {providerError && <small role="alert">{providerError}</small>}
          </section>
        )}
      </header>
      <div className="projection-body reference-body">
        <section className="projection-scene">
          <div className="projection-bar">
            <strong>
              {edit
                ? l("眼圈定位与修边", "Patch placement")
                : l("模型预览", "Model preview")}
            </strong>
            {view && items.length > 0 && (
              <button
                className="cym-btn"
                disabled={saving}
                onClick={() => setEdit(!edit)}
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
                  mesh={bound.mesh}
                  hidden={hidden}
                  axes={axes}
                  orbit={!busy && !saving}
                  regions={highlights}
                  onError={setViewError}
                />
              )}
            </div>
            {edit && view && (
              <ContourEditor
                image={view.image}
                items={items}
                active={active}
                onActive={setActive}
                onPlace={locate}
                onChange={change}
                disabled={saving}
                lang={language}
                edgePick={edgePick}
                picking={placing || edgePick}
              />
            )}
          </div>
          <small>
            {edit
              ? name(active) + " · " + hints
              : view
                ? l(
                    "高亮面片即将写入分区。拖动旋转检查边缘与背面。",
                    "Highlighted faces are the exact selection. Orbit to inspect edges and the back.",
                  )
                : l(
                    "将白模转到近正面，再分析参考图。",
                    "Orient the unpainted model near frontal before analysis.",
                  )}
          </small>
        </section>
        <fieldset className="projection-settings" disabled={saving}>
          <ReferenceImages
            images={sources}
            primary={source?.id}
            disabled={saving || loading}
            zh={language === "zh"}
            onAdd={(files) => void addImages(files)}
            onPrimary={(id) => {
              clearResult();
              setPrimary(id);
            }}
            onView={(id, view: ReferenceView) => {
              clearResult();
              setSources((previous) => previous.map((item) =>
                item.id === id ? { ...item, view } : item,
              ));
            }}
            onRemove={(id) => {
              clearResult();
              setSources((previous) => previous.filter((item) => item.id !== id));
              if (id === primary) setPrimary(undefined);
            }}
          />
          {providerEndpointReady && (
            <small>
              {needsHttpPermission
                ? l("当前端点是 HTTP，请在视觉服务中勾选「允许此端点使用 HTTP」。", "Enable HTTP for this endpoint in Vision providers.")
                : l("AI 分析会将参考图和白模视图发送至", "AI analysis sends the images and model view to") + " " + config.endpoint}
            </small>
          )}
          <button
            className="cym-btn"
            disabled={loading || providerOpen || busy ||
              (providerConfigured && (!source || revision === null || !!viewError))}
            onClick={() => providerConfigured ? void analyze(true) : setProviderOpen(true)}
          >
            {providerConfigured
              ? l("用视觉 AI 建议眼圈", "Suggest with vision AI")
              : l("配置视觉服务", "Set up vision provider")}
          </button>
          <button
            className="cym-btn"
            disabled={!source || loading || providerOpen || busy || revision === null || !!viewError}
            onClick={() => void analyze(false)}
          >
            {l("本地提取暗色轮廓", "Extract dark contours locally")}
          </button>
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
                  clearResult();
                  setNote(l("已停止等待。可以重试 AI，或改用本地提取。", "Stopped waiting. Retry AI or extract contours locally."));
                }}>
                  {l("停止等待", "Stop waiting")}
                </button>
              )}
            </div>
          )}
          {saving && <ReferenceProgress label={l("正在写入分区…", "Applying regions…")} />}
          {visionResult && (
            <div className="reference-result-summary" role="status">
              {l(
                `AI 已生成 ${visionResult.count} 个眼圈候选 · 用时 ${visionResult.seconds} 秒`,
                `AI found ${visionResult.count} eye patch candidates · ${visionResult.seconds} seconds`,
              )}
            </div>
          )}
          {note && <small>{note}</small>}
          {placing && edit && (
            <small>{l("请在左侧白模上点选，选中后会标记眼位并切换到下一侧。", "Click the model on the left. An eye marker appears and the next side becomes active.")}</small>
          )}
          {items.map((c) => (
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
          {view && chosen?.accepted && chosen.contour.length > 0 && (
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
              {l(
                "左右眼圈重叠，请调整边界或仅采纳一侧。",
                "The patches overlap. Edit the outline or accept only one side.",
              )}
            </small>
          )}
          {view && (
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
            : l("确认选中分区", "Confirm selected regions")}
        </button>
      </footer>
    </dialog>
  );
}
