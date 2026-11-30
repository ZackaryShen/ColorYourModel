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
import "./projection.css";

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

  const canApply = preview && view === "baked" && drawn === preview.converted && !saving && !renderError;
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
          aria-pressed={selected === choice}
          onClick={() => onSelect(choice)}
        >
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
      onKeyDown={(e) => e.stopPropagation()}
      onCancel={(e) => {
        e.preventDefault();
        if (!applying.current) onClose();
      }}
    >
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
        <h2 id="projection-title">{title}</h2>
        <span>{useAppStore.getState().tabs.find((t) => t.id === tab)?.name}</span>
      </header>
      <div className="projection-body">
        <section className="projection-scene">
          <div className="projection-bar">
            {buttons(
              [
                ["raw", label("原图效果", "Original image")],
                ["baked", label("烘焙结果", "Baked colors")],
              ],
              view,
              setView,
            )}
            {working && <span role="status">{label("正在烘焙…", "Baking…")}</span>}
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
              result={view === "baked" ? (preview?.converted ?? null) : null}
              gesture={saving ? "orbit" : gesture}
              onTransform={transform}
              onDraw={setDrawn}
              onError={setRenderError}
            />
          )}
          <small>
            {continued && !placed && params.mode === "local" ? (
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
            ) : gesture === "scale" && placed && params.mode === "local" ? (
              label(
                "拖动外框角点缩放图案，也可用右侧滑条。",
                "Drag a corner handle or use the width slider to resize the image.",
              )
            ) : params.mode === "whole" || gesture === "orbit" ? (
              label("拖动旋转视图，滚轮缩放。", "Drag to orbit. Scroll to zoom.")
            ) : (
              label(
                "点击模型重新放置图案，或将材质拖到表面。选择「查看」可绕转模型。",
                "Click the model to place the image, or drag a material onto its surface. Choose Orbit to inspect.",
              )
            )}
          </small>
        </section>
        <fieldset disabled={saving || !!bindingError} className="projection-settings">
          <h3>{label("投影素材", "Source image")}</h3>
          <button className="cym-btn projection-file" onClick={chooseFile}>
            {fileName || label("选择 PNG / JPEG…", "Choose PNG / JPEG…")}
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
              </button>
            ))}
          </div>
          <h3>{label("覆盖方式", "Coverage")}</h3>
          {buttons(
            [
              ["local", label("局部投影", "Local decal")],
              ["whole", label("整件平铺", "Tile whole model")],
            ],
            params.mode,
            (mode) => transform({ mode }),
          )}
          {params.mode === "local" ? (
            buttons(
              [
                ["move", label("移动", "Move")],
                ["rotate", label("旋转", "Rotate")],
                ["scale", label("缩放", "Scale")],
                ["orbit", label("查看", "Orbit")],
              ],
              gesture,
              setGesture,
            )
          ) : (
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
      <footer>
        {failure && <span role="alert">{failure}</span>}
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
        <button className="cym-btn" disabled={saving} onClick={onClose}>
          {label("取消", "Cancel")}
        </button>
        {params.mode === "local" && (
          <button className="cym-btn" disabled={!canApply} onClick={() => void apply(true)}>
            {label("应用并继续", "Apply and continue")}
          </button>
        )}
        <button className="cym-btn projection-apply" disabled={!canApply} onClick={() => void apply(false)}>
          {saving ? label("正在应用…", "Applying…") : label("应用到当前盘", "Apply to plate")}
        </button>
      </footer>
    </dialog>
  );
}
