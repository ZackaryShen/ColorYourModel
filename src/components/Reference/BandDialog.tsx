import { useEffect, useMemo, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { useAppStore } from "../../store/appStore";
import { decodeMeshResponse } from "../../utils/meshResponse";
import type { MeshData } from "../../types/mesh";
import { ReferenceViewport } from "./ReferenceViewport";
import { fitBand, type Point } from "./band";
import { captureReference } from "./referenceBinding";
import "../Projection/projection.css";

interface Props {
  tab: number;
  mesh: MeshData;
  axes: { right: Point; up: Point };
  onClose: () => void;
  applying: React.MutableRefObject<boolean>;
}
interface Pick {
  face: number;
  position: Point;
}

export function BandDialog({ tab, axes, onClose, applying }: Props) {
  const zh = useAppStore((s) => s.language) === "zh";
  const [binding, setBinding] =
    useState<Awaited<ReturnType<typeof captureReference>>>();
  const mesh = binding?.mesh;
  const hidden = useMemo(() => new Set(binding?.hidden), [binding]);
  const tr = (cn: string, en: string) => (zh ? cn : en);
  const dialog = useRef<HTMLDialogElement>(null);
  const worker = useRef<Worker | null>(null);
  const revision = binding?.revision;
  const timer = useRef<number>();
  const [picks, setPicks] = useState<Pick[]>([]);
  const [width, setWidth] = useState(5);
  const [notch, setNotch] = useState(30);
  const [faces, setFaces] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [bindError, setBindError] = useState("");
  useEffect(() => {
    let live = true;
    dialog.current?.showModal();
    void captureReference(tab)
      .then((snapshot) => {
        if (live) setBinding(snapshot);
      })
      .catch((e) => {
        if (live) setBindError(String(e));
      });
    return () => {
      live = false;
      clearTimeout(timer.current);
      worker.current?.terminate();
      worker.current = null;
    };
  }, [tab]);

  function resetPreview() {
    clearTimeout(timer.current);
    worker.current?.terminate();
    worker.current = null;
    setBusy(false);
    setFaces([]);
    setError("");
  }
  function preview() {
    if (!binding || !mesh) return;
    resetPreview();
    try {
      const points = picks.map((p) => p.position);
      fitBand(points);
      const run = new Worker(new URL("./band.worker.ts", import.meta.url), {
        type: "module",
      });
      worker.current = run;
      setBusy(true);
      const finish = (message?: string, indices?: number[]) => {
        if (worker.current !== run) return;
        clearTimeout(timer.current);
        run.terminate();
        worker.current = null;
        setBusy(false);
        if (message) setError(message);
        else if (indices?.length) setFaces(indices);
        else
          setError(
            tr(
              "色带未覆盖外壁面。请检查点位、带宽与网格密度。",
              "No outer-wall faces selected. Check picks, width and mesh density.",
            ),
          );
      };
      timer.current = window.setTimeout(
        () =>
          finish(
            tr(
              "色带计算超时，请缩小模型后重试。",
              "Band calculation timed out. Retry with a smaller mesh.",
            ),
          ),
        60000,
      );
      run.onmessage = (e) => finish(e.data.error, e.data.indices);
      run.onerror = (e) =>
        finish(
          e.message || tr("OpenSCAD 计算失败", "OpenSCAD evaluation failed"),
        );
      run.postMessage({
        mesh: {
          vertices: mesh.vertices,
          faces: mesh.faces,
          segmentLabels: mesh.segmentLabels,
        },
        points,
        wallFace: picks[3].face,
        width,
        notch,
        hidden: binding.hidden,
      });
    } catch (e) {
      resetPreview();
      setError(String(e));
    }
  }
  async function apply() {
    if (applying.current || !faces.length || revision == null || !mesh) return;
    applying.current = true;
    setSaving(true);
    try {
      const result = decodeMeshResponse(
        await invoke<ArrayBuffer | MeshData>("apply_reference_regions", {
          tabId: tab,
          revision,
          regions: [{ name: tr("杯口色带", "Rim band"), faceIndices: faces }],
        }),
      );
      if (!result || result.tabId !== tab) throw Error("Unexpected plate");
      if (useAppStore.getState().activeTabId === tab) {
        useAppStore
          .getState()
          .setMeshData({ ...result, bbox: mesh.bbox }, true);
        useAppStore.setState({ segmentView: true });
      }
      onClose();
    } catch (e) {
      setError(String(e));
      setFaces([]);
    } finally {
      applying.current = false;
      setSaving(false);
    }
  }
  const step = [
    tr("点选圆形杯口边缘的第一点", "Pick a point on the circular rim"),
    tr(
      "沿杯口绕约三分之一圈，点选第二点",
      "Pick the second rim point roughly a third of the way around",
    ),
    tr("继续沿杯口点选第三点", "Pick a third, well-spaced rim point"),
    tr(
      "点选缺口方向的杯子外壁，略低于杯沿",
      "Pick the outer wall just below the rim, towards the notch",
    ),
    tr(
      "确认点位和尺寸后预览色带",
      "Preview the band after checking the picks and dimensions",
    ),
  ][picks.length];
  return (
    <dialog
      ref={dialog}
      className="projection-dialog"
      aria-labelledby="band-title"
      onKeyDown={(e) => e.stopPropagation()}
      onCancel={(e) => {
        e.preventDefault();
        if (!saving) onClose();
      }}
    >
      <header>
        <h2 id="band-title">{tr("OpenSCAD 杯口色带", "OpenSCAD rim band")}</h2>
      </header>
      <div className="projection-body">
        <div className="projection-scene">
          <div className="projection-stage">
            {mesh && (
              <ReferenceViewport
                mesh={mesh}
                hidden={hidden}
                axes={axes}
                regions={
                  faces.length
                    ? [{ faceIndices: faces, color: "#27bda0" }]
                    : picks.map((p) => ({
                        faceIndices: [p.face],
                        color: "#eaa342",
                      }))
                }
                onError={setError}
                onPick={(face, position) => {
                  if (!saving && picks.length < 4) {
                    resetPreview();
                    setPicks([...picks, { face, position }]);
                  }
                }}
              />
            )}
          </div>
        </div>
        <fieldset className="projection-settings" disabled={saving}>
          <strong>{step}</strong>
          <small>
            {tr(
              "拖动旋转，单击取点。适用于平整的圆形杯口。",
              "Drag to orbit and click to pick. Use a planar circular rim.",
            )}
          </small>
          <button
            className="cym-btn"
            disabled={!picks.length}
            onClick={() => {
              resetPreview();
              setPicks(picks.slice(0, -1));
            }}
          >
            {tr("撤回上一点", "Undo last pick")} ({picks.length}/4)
          </button>
          <label>
            {tr("带宽（mm）", "Band width (mm)")}{" "}
            <input
              type="number"
              min="0.1"
              step="0.5"
              value={width || ""}
              onChange={(e) => {
                resetPreview();
                setWidth(Number(e.target.value));
              }}
            />
          </label>
          <label>
            {tr("缺口角度（°）", "Notch angle (°)")}{" "}
            <input
              type="number"
              min="0"
              max="120"
              value={notch}
              onChange={(e) => {
                resetPreview();
                setNotch(Number(e.target.value));
              }}
            />
          </label>
          <button
            className="cym-btn"
            disabled={
              picks.length !== 4 ||
              busy ||
              width <= 0 ||
              notch < 0 ||
              notch > 120 ||
              revision == null
            }
            onClick={preview}
          >
            {busy
              ? tr("正在计算…", "Computing…")
              : tr("预览色带", "Preview band")}
          </button>
          {!!faces.length && (
            <output>
              {tr("候选面数", "Selected faces")} · {faces.length}
            </output>
          )}
          {(error || bindError) && <p role="alert">{error || bindError}</p>}
        </fieldset>
      </div>
      <footer>
        <button className="cym-btn" disabled={saving} onClick={onClose}>
          {tr("取消", "Cancel")}
        </button>
        <button
          className="cym-btn"
          disabled={!faces.length || saving || busy || !!error || !!bindError}
          onClick={() => void apply()}
        >
          {tr("确认为分区", "Apply region")}
        </button>
      </footer>
    </dialog>
  );
}
