import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { open } from "@tauri-apps/plugin-dialog";
import { useAppStore } from "../../store/appStore";
import { decodeMeshResponse } from "../../utils/meshResponse";
import type { MeshData } from "../../types/mesh";
import { ProjectionCanvas, type Gesture, type ProjectionPlacement } from "./ProjectionCanvas";
import {
  clampProjectionWidth,
  decodeSourcePreview,
  materials,
  materialUrls,
  nextId,
  type Axis,
  type BakePreview,
  type Params,
  type SourcePreview,
} from "./projection";
import { StudioButton, StudioZoom } from "../Reference/Studio";
import { WorkspaceIcon } from "../WorkspaceIcon";
import "./projection.css";

const gestureIcons = {
  move: <path d="M3 12h18M12 3v18M9 6l3-3 3 3m-6 12 3 3 3-3M6 9l-3 3 3 3m12-6 3 3-3 3" />,
  rotate: <path d="M4 10a8 8 0 1 1 1.4 7M4 4v6h6" />,
  scale: <path d="M4 14v6h6m4-16h6v6M4 20l16-16" />,
  orbit: <><circle cx="12" cy="12" r="7" /><ellipse cx="12" cy="12" rx="11" ry="4" transform="rotate(-25 12 12)" /></>,
};

function readProjectionMesh<T>(response: ArrayBuffer) {
  const mesh = decodeMeshResponse(response) as (MeshData & { details: T }) | null;
  if (!mesh?.details) throw new Error("Incomplete projection preview");
  return mesh;
}

async function getBinding(tab: number): Promise<{ revision: number; model: MeshData; hidden: Set<number> }> {
  const model = readProjectionMesh<{ revision: number; hiddenLabels: number[] }>(
    await invoke<ArrayBuffer>("begin_projection", { tabId: tab }),
  );
  return { revision: model.details.revision, model, hidden: new Set(model.details.hiddenLabels) };
}

interface Props {
  tab: number;
  mesh: MeshData;
  axes: { right: Axis; up: Axis };
  onClose: () => void;
  applying: React.MutableRefObject<boolean>;
}
type Source = { preset: string } | { file: string };
const cancelJob = (jobId: number) => {
  void invoke("cancel_projection", { jobId }).catch(() => {});
};
const releaseSource = (sourceId: number) => {
  void invoke("release_projection_source", { sourceId }).catch(() => {});
};

export function ProjectionDialog({ tab, mesh, axes, onClose, applying }: Props) {
  const zh = useAppStore((s) => s.language) === "zh";
  const label = (cn: string, en: string) => (zh ? cn : en);
  const canvas = useRef<ProjectionPlacement>(null);
  const releasedOutsideTile = useRef(false);
  const dragStart = useRef<{ id: number; x: number; y: number } | null>(null);
  const [drag, setDrag] = useState<{ x: number; y: number; url: string; valid: boolean } | null>(null);
  const [continued, setContinued] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const mounted = useRef(false);
  const sourceId = useRef(0);
  const currentJob = useRef(0);
  const [binding, setBinding] = useState<Awaited<ReturnType<typeof getBinding>> | null>(null);
  const [source, setSource] = useState<Source>({ preset: "oak" });
  const [zoomSource, setZoomSource] = useState(false);
  const [image, setImage] = useState<SourcePreview | null>(null);
  const span = Math.max(...mesh.bbox.max.map((v, i) => v - mesh.bbox.min[i]));
  const scaleMax = Math.log(clampProjectionWidth(Math.max(0.02, span * 2)));
  const scaleMin = Math.log(clampProjectionWidth(Math.max(0.01, span * 0.01)));
  const [params, setParams] = useState<Params>(() => {
    const { min, max } = mesh.bbox;
    return {
      mode: "local",
      ...axes,
      widthMm: clampProjectionWidth(span * 0.45),
      anchor: min.map((v, i) => (v + max[i]) / 2) as Axis,
      rotationDeg: 0,
      mirror: false,
      colorLimit: 8,
    };
  });
  const [placed, setPlaced] = useState(false);
  const [gesture, setGesture] = useState<Gesture>("move");
  const [view, setView] = useState<"raw" | "baked">("baked");
  const [comparing, setComparing] = useState(false);
  const visibleView = comparing ? (view === "raw" ? "baked" : "raw") : view;
  useEffect(() => {
    const release = () => setComparing(false);
    window.addEventListener("blur", release);
    return () => window.removeEventListener("blur", release);
  }, []);
  const [preview, setPreview] = useState<BakePreview | null>(null);
  const [drawn, setDrawn] = useState<MeshData | null>(null);
  const [working, setWorking] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [bindingError, setBindingError] = useState("");
  const [renderError, setRenderError] = useState("");
  const [retry, setRetry] = useState(0);

  const invalidate = () => {
    if (currentJob.current) cancelJob(currentJob.current);
    currentJob.current = 0;
    setComparing(false);
    setPreview(null);
    setDrawn(null);
    setError("");
    setWorking(false);
  };
  const transform = (patch: Partial<Params>, place = false) => {
    if (applying.current) return;
    invalidate();
    if (place) setPlaced(true);
    setParams((old) => ({ ...old, ...patch }));
  };
  const selectSource = (next: Source) => {
    if (
      applying.current ||
      ("preset" in next && "preset" in source && source.preset === next.preset && image)
    )
      return;
    invalidate();
    if (sourceId.current) releaseSource(sourceId.current);
    sourceId.current = 0;
    setImage(null);
    setSource(next);
    setParams((p) => ({ ...p, mirror: "file" in next }));
  };
  const chooseFile = async () => {
    try {
      const path = await open({
        multiple: false,
        filters: [{ name: "PNG / JPEG", extensions: ["png", "jpg", "jpeg"] }],
      });
      if (mounted.current && typeof path === "string") selectSource({ file: path });
    } catch (e) {
      if (mounted.current) setError(String(e));
    }
  };

  useLayoutEffect(() => {
    mounted.current = true;
    const el = dialog.current!;
    el.showModal();
    let active = true;
    getBinding(tab)
      .then((next) => {
        if (active) setBinding(next);
      })
      .catch((e) => {
        if (active) setBindingError(String(e));
      });
    return () => {
      active = mounted.current = false;
      el.close();
    };
  }, [tab, mesh]);

  useEffect(() => {
    if (bindingError) return;
    const id = nextId();
    sourceId.current = id;
    invoke<ArrayBuffer>("load_projection_source", { sourceId: id, source })
      .then((result) => {
        if (mounted.current && sourceId.current === id) setImage(decodeSourcePreview(result));
      })
      .catch((e) => {
        if (mounted.current && sourceId.current === id) setError(String(e));
      });
    return () => {
      releaseSource(id);
      if (sourceId.current === id) sourceId.current = 0;
    };
  }, [source, bindingError]);

  useEffect(() => {
    if (!binding || !image || !params.widthMm || !(placed || params.mode === "whole")) return;
    const jobId = nextId();
    currentJob.current = jobId;
    setWorking(true);
    const timer = window.setTimeout(() => {
      invoke<ArrayBuffer>("prepare_projection", {
        tabId: tab,
        revision: binding.revision,
        sourceId: sourceId.current,
        jobId,
        params,
      })
        .then((data) => {
          if (currentJob.current === jobId) {
            const converted = readProjectionMesh<Omit<BakePreview, "converted">>(data);
            setPreview({ ...converted.details, converted });
            setWorking(false);
          }
        })
        .catch((e) => {
          if (currentJob.current === jobId) {
            setError(String(e));
            setWorking(false);
          }
        });
    }, 220);
    return () => {
      window.clearTimeout(timer);
      cancelJob(jobId);
      if (currentJob.current === jobId) currentJob.current = 0;
    };
  }, [binding, image, params, placed, retry, tab]);

  const canApply = preview && !comparing && view === "baked" && drawn === preview.converted && !saving && !renderError;
  const apply = async (keepOpen: boolean) => {
    const jobId = currentJob.current;
    if (!canApply || !jobId || applying.current) return;
    applying.current = true;
    setSaving(true);
    try {
      const dto = decodeMeshResponse(await invoke<ArrayBuffer | MeshData>("apply_projection", { jobId }));
      if (!dto || dto.tabId !== tab) throw Error("Unexpected projection plate");
      const state = useAppStore.getState();
      if (state.activeTabId === tab) {
        state.setMeshData({ ...dto, bbox: mesh.bbox }, true);
        useAppStore.setState({ segmentView: false });
      }
      if (keepOpen) {
        try {
          setBinding(await getBinding(tab));
        } catch (e) {
          setBinding((previous) => previous && { ...previous, model: dto });
          setBindingError(String(e));
        }
        invalidate();
        setPlaced(false);
        setGesture("move");
        setContinued(true);
      } else {
        onClose();
      }
    } catch (e) {
      invalidate();
      setError(String(e));
    } finally {
      applying.current = false;
      if (mounted.current) setSaving(false);
    }
  };
  const title = label("图片投影", "Image projection");
  const fileName = "file" in source ? source.file.split(/[\\/]/).pop() : null;
  const slider = (key: "colorLimit" | "rotationDeg", caption: string, min: number, max: number) => (
    <label className="projection-slider">
      <span>{caption}</span>
      <output>
        {Number(params[key].toFixed(1))}
        {key === "rotationDeg" ? "°" : ""}
      </output>
      <input
        type="range"
        aria-label={caption}
        min={min}
        max={max}
        value={params[key]}
        onChange={(e) => transform({ [key]: Number(e.target.value) })}
      />
    </label>
  );
  const buttons = <K extends string>(
    choices: readonly (readonly [K, string])[],
    selected: K,
    onSelect: (choice: K) => void,
  ) => (
    <div className="projection-choices">
      {choices.map(([choice, text]) => (
        <button
          key={choice}
          className="cym-btn"
          disabled={saving}
          aria-pressed={selected === choice}
          onClick={() => onSelect(choice)}
        >
          {choice in gestureIcons && (
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor"
              strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              {gestureIcons[choice as Gesture]}
            </svg>
          )}
          {text}
        </button>
      ))}
    </div>
  );
  const failure = bindingError || renderError || error;
  return (
    <dialog
      ref={dialog}
      aria-modal="true"
      aria-labelledby="projection-title"
      className="projection-dialog"
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key.toLowerCase() === "c" && !e.repeat && !e.ctrlKey && !e.metaKey && !e.altKey &&
            !e.nativeEvent.isComposing && preview && !saving) {
          e.preventDefault();
          setComparing(true);
        }
      }}
      onKeyUp={(e) => {
        if (e.key.toLowerCase() === "c") setComparing(false);
      }}
      onCancel={(e) => {
        e.preventDefault();
        if (!applying.current) onClose();
      }}
    >
      {zoomSource && image && <StudioZoom title={fileName || label("投影素材", "Source image")} image={image} zh={zh} close={() => setZoomSource(false)}/>}
      {drag && (
        <div
          className="projection-drag-preview"
          data-valid={drag.valid}
          style={{ left: drag.x, top: drag.y }}
          aria-hidden="true"
        >
          <img alt="" src={drag.url} />
          <b>{drag.valid ? "✓" : "×"}</b>
        </div>
      )}
      <header>
        <WorkspaceIcon name="projection" size={20} />
        <h2 id="projection-title">{title}</h2>
        <span>{useAppStore.getState().tabs.find((t) => t.id === tab)?.name}</span>
        <button className="cym-btn" disabled={saving} onClick={onClose}>
          {label("取消", "Cancel")}
        </button>
        {params.mode === "local" && (
          <button className="cym-btn" disabled={!canApply} onClick={() => void apply(true)}>
            {label("应用并继续", "Apply and continue")}
          </button>
        )}
        <button className="cym-btn projection-apply" disabled={!canApply} onClick={() => void apply(false)}>
          <WorkspaceIcon name="check" />
          {saving ? label("正在应用…", "Applying…") : label("应用到当前盘", "Apply to plate")}
        </button>
      </header>
      <div className="projection-body">
        <section className="projection-scene">
          <div className="projection-bar">
            {buttons(
              [
                ["raw", label("原图效果", "Original image")],
                ["baked", label("烘焙结果", "Baked colors")],
              ],
              visibleView,
              choice => { setComparing(false); setView(choice); },
            )}
            <button className="cym-btn projection-compare" disabled={!preview || saving}
              aria-pressed={comparing} aria-keyshortcuts="C"
              onPointerDown={e => {
                if (e.button !== 0) return;
                e.currentTarget.setPointerCapture(e.pointerId);
                setComparing(true);
              }}
              onLostPointerCapture={() => setComparing(false)}
              onPointerUp={() => setComparing(false)}
              onPointerCancel={() => setComparing(false)}
              onClick={e => {
                if (!e.detail) setView(view === "raw" ? "baked" : "raw");
              }}>
              <WorkspaceIcon name="split" />
              {label("按住对比", "Hold to compare")} <kbd aria-hidden="true">C</kbd>
            </button>
            <button className="cym-btn projection-fit" onClick={() => canvas.current?.resetView()}
              title={label("重置视图", "Reset view")} aria-label={label("重置视图", "Reset view")}>
              <WorkspaceIcon name="fit" size={18} />
            </button>
          </div>
          {binding && (
            <ProjectionCanvas
              ref={canvas}
              model={binding.model}
              hidden={binding.hidden}
              params={params}
              placed={placed}
              autoPlace={!binding.model.hasProjectionPaint && !continued}
              source={image}
              result={preview?.converted ?? null}
              showBaked={visibleView === "baked"}
              previewLabel={label("三维投影预览", "3D projection preview")}
              gesture={saving || comparing ? "orbit" : gesture}
              onTransform={transform}
              onDraw={setDrawn}
              onError={setRenderError}
            />
          )}
          {params.mode === "local" && (
            <div className="projection-tools">
              {buttons(
                [
                  ["move", label("移动", "Move")],
                  ["rotate", label("旋转", "Rotate")],
                  ["scale", label("缩放", "Scale")],
                  ["orbit", label("查看", "Orbit")],
                ],
                gesture,
                setGesture,
              )}
            </div>
          )}
          <small>
            {working ? (
              <span role="status" aria-label={label("正在烘焙…", "Baking…")}>
                {label("正在烘焙，当前显示原图效果…", "Baking… Original image shown until ready.")}
              </span>
            ) : view === "raw" && preview ? (
              label("切换至烘焙结果，确认后即可应用。", "Switch to Baked colors to review and apply.")
            ) : continued && !placed && params.mode === "local" ? (
              <span role="status">
                {label(
                  "上一处已应用。点击模型或拖入材质，放置下一处。",
                  "Placement applied. Choose where to place the next image.",
                )}
              </span>
            ) : params.mode === "local" &&
              !placed &&
              binding?.model.hasProjectionPaint &&
              gesture !== "orbit" ? (
              label(
                "点击模型或拖入材质，放置下一处。",
                "Click the model or drag a material to place the next image.",
              )
            ) : gesture === "rotate" && placed && params.mode === "local" ? (
              label("拖动顶部圆柄旋转图案，或用右侧滑条调整方向。",
                "Drag the round handle to rotate, or use the orientation slider.")
            ) : gesture === "scale" && placed && params.mode === "local" ? (
              label(
                "拖动外框角点缩放图案，也可用右侧滑条。",
                "Drag a corner handle or use the width slider to resize the image.",
              )
            ) : params.mode === "whole" || gesture === "orbit" ? (
              label("拖动旋转视图，滚轮缩放。", "Drag to orbit. Scroll to zoom.")
            ) : (
              label(
                "点击模型放置 · 拖动图案移动 · 角点缩放 · 圆柄旋转 · Alt + 拖动查看",
                "Click to place · Drag to move · Corners resize · Round handle rotates · Alt + drag to orbit",
              )
            )}
          </small>
        </section>
        <fieldset disabled={saving || !!bindingError} className="projection-settings">
          <h3><WorkspaceIcon name="projection" />{label("投影素材", "Source image")}
            <StudioButton name="zoomIn" label={label("放大查看素材", "Inspect source image")} disabled={!image} run={() => setZoomSource(true)}/>
          </h3>
          <button className="cym-btn projection-file" onClick={chooseFile} title={fileName ?? undefined} aria-pressed={!!fileName}>
            <WorkspaceIcon name="export" />
            <span>{fileName || label("选择 PNG / JPEG…", "Choose PNG / JPEG…")}</span>
          </button>
          <div className="projection-materials">
            {materials.map(([id, cn, en]) => (
              <button
                key={id}
                className="cym-btn"
                aria-pressed={"preset" in source && source.preset === id}
                onDragStart={(e) => e.preventDefault()}
                onPointerDown={(e) => {
                  releasedOutsideTile.current = false;
                  if (params.mode !== "local" || e.button !== 0 || !e.isPrimary) return;
                  dragStart.current = { id: e.pointerId, x: e.clientX, y: e.clientY };
                  e.currentTarget.setPointerCapture(e.pointerId);
                }}
                onPointerMove={(e) => {
                  const start = dragStart.current;
                  if (!start || start.id !== e.pointerId) return;
                  if (!drag && Math.hypot(e.clientX - start.x, e.clientY - start.y) < 5) return;
                  setDrag({
                    x: e.clientX,
                    y: e.clientY,
                    url: materialUrls[`../../../assets/projection/${id}.png`],
                    valid: canvas.current?.canPlaceAt(e.clientX, e.clientY) ?? false,
                  });
                }}
                onLostPointerCapture={() => {
                  dragStart.current = null;
                  setDrag(null);
                }}
                onPointerUp={(e) => {
                  dragStart.current = null;
                  setDrag(null);
                  if (params.mode !== "local" || e.button !== 0) return;
                  const { left, right, top, bottom } = e.currentTarget.getBoundingClientRect();
                  releasedOutsideTile.current =
                    e.clientX < left || e.clientX >= right || e.clientY < top || e.clientY >= bottom;
                  if (releasedOutsideTile.current && canvas.current?.placeAt(e.clientX, e.clientY)) {
                    selectSource({ preset: id });
                  }
                }}
                onClick={(e) => {
                  // Pointer capture sends a click to the original tile even after a missed drop.
                  if (e.detail === 0 || !releasedOutsideTile.current) selectSource({ preset: id });
                  releasedOutsideTile.current = false;
                }}
              >
                <img alt="" draggable={false} src={materialUrls[`../../../assets/projection/${id}.png`]} />
                <span>{label(cn, en)}</span>
                {"preset" in source && source.preset === id &&
                  <WorkspaceIcon name="check" className="projection-selected" size={13} />}
              </button>
            ))}
          </div>
          <h3><WorkspaceIcon name="sliders" />{label("覆盖方式", "Coverage")}</h3>
          {buttons(
            [
              ["local", label("局部投影", "Local decal")],
              ["whole", label("整件平铺", "Tile whole model")],
            ],
            params.mode,
            (mode) => transform({ mode }),
          )}
          {params.mode === "whole" && (
            <label>
              <input
                type="checkbox"
                checked={params.mirror}
                disabled={"preset" in source}
                onChange={(e) => transform({ mirror: e.target.checked })}
              />
              {label("镜像重复", "Mirror repeat")}
            </label>
          )}
          <label className="projection-width">
            {label("图案宽度", "Pattern width")}{" "}
            <input
              type="number"
              min=".01"
              step="any"
              max="1000000"
              value={Number(params.widthMm.toFixed(3)) || ""}
              onChange={(e) => transform({ widthMm: Math.min(1e6, Math.max(0, Number(e.target.value))) })}
            />{" "}
            mm
          </label>
          <input
            className="projection-width-slider"
            type="range"
            aria-label={label("缩放图案宽度", "Scale pattern width")}
            aria-valuetext={`${Number(params.widthMm.toFixed(3))} mm`}
            min={0}
            max={1000}
            value={Math.round(
              (1000 *
                (Math.min(scaleMax, Math.max(scaleMin, Math.log(clampProjectionWidth(params.widthMm)))) -
                  scaleMin)) /
                (scaleMax - scaleMin || 1),
            )}
            onChange={(e) =>
              transform({
                widthMm: clampProjectionWidth(
                  Math.exp(scaleMin + ((scaleMax - scaleMin) * Number(e.target.value)) / 1000),
                ),
              })
            }
          />
          {slider("rotationDeg", label("方向", "Orientation"), -180, 180)}
          {slider("colorLimit", label("色数上限", "Color limit"), 1, 16)}
          {preview && (
            <div className="projection-stats">
              <strong>
                {label("覆盖", "Covered")} {preview.covered.toLocaleString()} /{" "}
                {preview.converted.faceCount.toLocaleString()} {label("面", "faces")}
              </strong>
              <div className="projection-swatches">
                {preview.palette.map((rgb) => (
                  <i
                    key={rgb.join()}
                    title={rgb.join(", ")}
                    style={{ backgroundColor: `rgb(${rgb.join(",")})` }}
                  />
                ))}
              </div>
              {preview.warning && (
                <small>
                  {preview.warning === "history"
                    ? label(
                        "为保留撤销历史，已降低细分精度。",
                        "Subdivision reduced to preserve undo history.",
                      )
                    : preview.warning.includes("coordinate precision")
                      ? label("继续细分会超出模型的坐标精度，已保留当前结果。", preview.warning)
                      : preview.converted.faceCount === binding?.model.faceCount
                        ? label(
                            "已使用原有面片烘焙。放大图案可显示更多细节。",
                            "Baked on the existing faces. Enlarge the pattern for more detail.",
                          )
                        : label("细分已达到预算。放大图案可显示更多细节。", preview.warning)}
                </small>
              )}
            </div>
          )}
        </fieldset>
      </div>
      {failure && <footer>
        <span role="alert">{failure}</span>
        {error && image && !bindingError && (
          <button
            className="cym-btn"
            onClick={() => {
              invalidate();
              setRetry((v) => v + 1);
            }}
          >
            {label("重试", "Retry")}
          </button>
        )}
      </footer>}
    </dialog>
  );
}
