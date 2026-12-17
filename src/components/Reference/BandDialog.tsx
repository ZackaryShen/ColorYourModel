import { useEffect, useMemo, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { useAppStore } from "../../store/appStore";
import { decodeMeshResponse } from "../../utils/meshResponse";
import type { MeshData } from "../../types/mesh";
import { ReferenceViewport } from "./ReferenceViewport";
import type { Point } from "./band";
import type { LocalVertexMove } from "./localGeometry";
import type { RecessPick } from "./recessEdit";
import type { BandJob } from "./band.worker";
import { captureReference } from "./referenceBinding";
import "../Projection/projection.css";

interface Props {
  tab: number;
  mesh: MeshData;
  axes: { right: Point; up: Point };
  onClose: () => void;
  applying: React.MutableRefObject<boolean>;
}
type ToolMode = BandJob["mode"];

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
  const [picks, setPicks] = useState<RecessPick[]>([]);
  const [width, setWidth] = useState(5);
  const [notch, setNotch] = useState(30);
  const [mode, setMode] = useState<ToolMode>("band");
  const [gearDelta, setGearDelta] = useState(1);
  const gear = mode === "wheel" || mode === "axle";
  const structural = mode === "piece";
  const [axis, setAxis] = useState<0 | 1 | 2>(0);
  const required = gear || structural ? 1 : 4;
  const part = gear && picks.length ? binding?.authoredAssembly?.find(
    r => r.firstFace <= picks[0].face && picks[0].face < r.endFace,
  ) : undefined;
  const editGeometry = mode !== "band";
  const [widthDelta, setWidthDelta] = useState(2);
  const [depthDelta, setDepthDelta] = useState(0);
  const [heightDelta, setHeightDelta] = useState(1);
  const [thicknessDelta, setThicknessDelta] = useState(0);
  const [vertices, setVertices] = useState<Float32Array>();
  const [moves, setMoves] = useState<LocalVertexMove[]>([]);
  const previewMesh = useMemo(
    () => mesh && vertices ? { ...mesh, vertices } : mesh,
    [mesh, vertices],
  );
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
    setVertices(undefined);
    setMoves([]);
    setError("");
  }
  function preview() {
    if (!binding || !mesh || (gear && !part)) return;
    resetPreview();
    try {
      const points = picks.map((p) => p.position);
      const run = new Worker(new URL("./band.worker.ts", import.meta.url), {
        type: "module",
      });
      worker.current = run;
      setBusy(true);
      const finish = (
        message?: string,
        indices?: number[],
        editedVertices?: Float32Array,
        editedMoves?: LocalVertexMove[],
      ) => {
        if (worker.current !== run) return;
        clearTimeout(timer.current);
        run.terminate();
        worker.current = null;
        setBusy(false);
        if (message) setError(message);
        else if (indices?.length) {
          setFaces(indices);
          setVertices(editedVertices);
          setMoves(editedMoves ?? []);
        } else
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
              "模板计算超时，请缩小模型后重试。",
              "Template calculation timed out. Retry with a smaller mesh.",
            ),
          ),
        60000,
      );
      run.onmessage = (e) => finish(e.data.error, e.data.indices, e.data.vertices, e.data.moves);
      run.onerror = (e) =>
        finish(
          e.message || tr("OpenSCAD 计算失败", "OpenSCAD evaluation failed"),
        );
      const options = {
        mesh: {
          vertices: mesh.vertices,
          faces: mesh.faces,
          segmentLabels: mesh.segmentLabels,
        },
        hidden: binding.hidden,
      };
      const job: BandJob = structural
        ? { ...options, mode, face: picks[0].face, axis, delta: gearDelta }
        : gear
        ? { ...options, mode, firstFace: part!.firstFace, endFace: part!.endFace, delta: gearDelta }
        : mode === "recess"
          ? { ...options, mode, picks, edit: { widthDelta, depthDelta } }
          : mode === "rim"
            ? { ...options, mode, points, edit: { depth: width, heightDelta, thicknessDelta } }
            : { ...options, mode, points, wallFace: picks[3].face, width, notch };
      run.postMessage(job);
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
      const region = {
        name: structural ? tr("局部尺寸调整", "Resized piece") : mode === "wheel" ? tr("轮胎外圈", "Tire band")
          : mode === "axle" ? tr("轮轴", "Axle pin")
          : mode === "recess" ? tr("开口槽内壁", "Slot walls")
          : mode === "rim" ? tr("杯口沿", "Cup rim") : tr("杯口色带", "Rim band"),
        faceIndices: faces,
      };
      const response = editGeometry
        ? await invoke<ArrayBuffer | MeshData>("apply_reference_geometry_variant", {
            tabId: tab, revision, moves, region,
          })
        : await invoke<ArrayBuffer | MeshData>("apply_reference_regions", {
            tabId: tab, revision, regions: [region],
          });
      const result = decodeMeshResponse(response);
      if (!result?.tabId || (!editGeometry && result.tabId !== tab)) {
        throw Error("Unexpected reference plate");
      }
      const store = useAppStore.getState();
      if (store.activeTabId === tab) {
        store.setMeshData(editGeometry ? result : { ...result, bbox: mesh.bbox }, true);
        if (editGeometry) store.setHiddenSegments(hidden);
        useAppStore.setState({ segmentView: true });
      }
      onClose();
    } catch (e) {
      setError(String(e));
      setFaces([]);
      setVertices(undefined);
      setMoves([]);
    } finally {
      applying.current = false;
      setSaving(false);
    }
  }
  const slotSteps = [
    tr("点选开口槽一侧内壁", "Pick the first inner side wall"),
    tr("在相近高度点选对侧内壁", "Pick the opposite inner wall at a similar height"),
    tr("点选开口槽后壁", "Pick the back wall of the slot"),
    tr("点选开口前缘中间", "Pick the front edge near the centre"),
    tr("核对宽度和前后深度的变化后预览", "Enter changes to the width and front-to-back depth"),
  ];
  const rimSteps = [
    tr("点选圆形杯口边缘的第一点", "Pick a point on the circular rim"),
    tr(
      "沿杯口绕约三分之一圈，点选第二点",
      "Pick the second rim point roughly a third of the way around",
    ),
    tr("继续沿杯口点选第三点", "Pick a third, well-spaced rim point"),
    tr(
      editGeometry ? "点选杯沿下方的外壁" : "点选缺口方向的杯子外壁，略低于杯沿",
      editGeometry ? "Pick the outer wall below the lip" : "Pick the outer wall just below the rim, towards the notch",
    ),
    tr(
      editGeometry ? "确认点位和尺寸后预览改形" : "确认点位和尺寸后预览色带",
      editGeometry ? "Preview the geometry change after checking the picks and dimensions" : "Preview the band after checking the picks and dimensions",
    ),
  ];
  const step = structural ? tr("点选独立件、顶部组件或圆底座", "Pick a separate piece, top or round base") : gear
    ? !picks.length ? tr("点选一个独立零件", "Pick a separate part")
      : part ? tr(`已选零件 ${part.objectId}`, `Selected part ${part.objectId}`)
        : tr("请撤回并点选独立零件", "Undo and pick a separate part")
    : (mode === "recess" ? slotSteps : rimSteps)[picks.length];
  const invalidEdit = gear || structural ? (gear && !part) || !Number.isFinite(gearDelta) || Math.abs(gearDelta) < .01 || Math.abs(gearDelta) > 2
    : mode === "recess"
    ? widthDelta === 0 && depthDelta === 0
    : width <= 0 || (mode === "rim" ? heightDelta === 0 && thicknessDelta === 0 : notch < 0 || notch > 120);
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
        <h2 id="band-title">{tr("OpenSCAD 局部分区与改形", "OpenSCAD regions and geometry")}</h2>
      </header>
      <div className="projection-body">
        <div className="projection-scene">
          <div className="projection-stage">
            {previewMesh && (
              <ReferenceViewport
                mesh={previewMesh}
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
                  if (!saving && picks.length < required) {
                    resetPreview();
                    setPicks([...picks, { face, position }]);
                  }
                }}
              />
            )}
          </div>
        </div>
        <fieldset className="projection-settings" disabled={saving}>
          <label>
            {tr("模板", "Template")}{" "}
            <select value={mode} onChange={(e) => {
              resetPreview();
              setPicks([]);
              setMode(e.target.value as ToolMode);
            }}>
              <option value="band">{tr("杯口色带", "Rim band")}</option>
              <option value="rim">{tr("杯口改形", "Cup rim geometry")}</option>
              <option value="piece">{tr("独立件与底座尺寸", "Piece and base dimensions")}</option>
              <option value="recess">{tr("开口槽改形", "Slot geometry")}</option>
              {!!binding?.authoredAssembly?.length && <>
                <option value="wheel">{tr("轮胎外径", "Tire diameter")}</option>
                <option value="axle">{tr("轮轴长度", "Axle length")}</option>
              </>}
            </select>
          </label>
          <strong>{step}</strong>
          <small>
            {structural ? tr("沿打印盘坐标调整单个组件，底座只可改宽度与深度。最多 5%，上限 2 mm。请检查接缝和间隙。", "Plate axes. Base width and depth only. Limit 5%, up to 2 mm. Check seams and clearances.") : gear ? tr("适用于平放的车轮或轴向对齐的圆销。最多改动 5%，上限 2 mm。预览后核对装配间隙。",
              "Use a flat wheel or axis-aligned pin. Limit 5%, up to 2 mm. Check assembly clearance after preview.")
              : mode === "recess"
              ? tr("拖动旋转，单击取点。适用于有对侧内壁和后壁的槽。", "Drag to orbit and click to pick. Use a slot with opposing side walls and a back wall.")
              : tr("拖动旋转，单击取点。适用于平整的圆形杯口。", "Drag to orbit and click to pick. Use a planar circular rim.")}
          </small>
          <button
            className="cym-btn"
            disabled={!picks.length}
            onClick={() => {
              resetPreview();
              setPicks(picks.slice(0, -1));
            }}
          >
            {tr("撤回上一点", "Undo last pick")} ({picks.length}/{required})
          </button>
          {structural && <label>
            {tr("调整方向", "Axis")}
            <select value={axis} onChange={e => { resetPreview(); setAxis(Number(e.target.value) as 0 | 1 | 2); }}>
              {["X", "Y", "Z"].map((name,i) => <option value={i} key={i}>{name}</option>)}
            </select>
          </label>}
          {gear || structural ? <label>
            {structural ? tr("尺寸变化（mm）", "Dimension change (mm)") : mode === "wheel" ? tr("外径变化（mm）", "Diameter change (mm)") : tr("长度变化（mm）", "Length change (mm)")}{" "}
            <input type="number" step="0.1" min="-2" max="2" value={gearDelta} onChange={e => {
              resetPreview();
              setGearDelta(Number(e.target.value));
            }} />
          </label> : mode === "recess" ? <>
            <label>
              {tr("槽宽变化（mm）", "Width change (mm)")}{" "}
              <input type="number" step="0.25" value={widthDelta} onChange={(e) => {
                resetPreview();
                setWidthDelta(Number(e.target.value));
              }} />
            </label>
            <label>
              {tr("前后深度变化（mm）", "Front-to-back depth change (mm)")}{" "}
              <input type="number" step="0.25" value={depthDelta} onChange={(e) => {
                resetPreview();
                setDepthDelta(Number(e.target.value));
              }} />
            </label>
          </> : <>
            <label>
              {editGeometry ? tr("改形深度（mm）", "Edit depth (mm)") : tr("带宽（mm）", "Band width (mm)")}{" "}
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
            {editGeometry ? <>
              <label>
                {tr("杯沿高度变化（mm）", "Lip height change (mm)")}{" "}
                <input type="number" step="0.25" value={heightDelta} onChange={(e) => {
                  resetPreview();
                  setHeightDelta(Number(e.target.value));
                }} />
              </label>
              <label>
                {tr("壁厚变化（mm）", "Wall thickness change (mm)")}{" "}
                <input type="number" step="0.1" value={thicknessDelta} onChange={(e) => {
                  resetPreview();
                  setThicknessDelta(Number(e.target.value));
                }} />
              </label>
            </> : (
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
            )}
          </>}
          <button
            className="cym-btn"
            disabled={
              picks.length !== required ||
              busy ||
              invalidEdit ||
              revision == null
            }
            onClick={preview}
          >
            {busy
              ? tr("正在计算…", "Computing…")
              : editGeometry ? tr("预览改形", "Preview geometry") : tr("预览色带", "Preview band")}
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
          {editGeometry ? tr("另开改形盘", "Create edited plate") : tr("确认为分区", "Apply region")}
        </button>
      </footer>
    </dialog>
  );
}
