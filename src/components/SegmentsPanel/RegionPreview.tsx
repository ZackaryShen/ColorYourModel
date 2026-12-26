import { Canvas } from "@react-three/fiber";
import { invoke } from "@tauri-apps/api/core";
import { OrbitControls } from "@react-three/drei";
import { useEffect, useMemo, useRef, useState } from "react";
import * as T from "three";
import { useAppStore } from "../../store/appStore";
import type { MeshData } from "../../types/mesh";
import type { SegmentationAlgorithm } from "../../types/segment";
import { segmentColorHex } from "../../utils/segmentPalette";
import { invokeTab } from "../../utils/tabCommand";
import { WorkspaceIcon } from "../WorkspaceIcon";

export type PreviewRequest = {
  selected: number[];
  angle: number;
  algorithm?: SegmentationAlgorithm;
  apply: () => void;
};

const selectionLimit = 250_000;
let sequence = 0;
export function previewFaces(mesh: Pick<MeshData, "segmentLabels">, selection: number[]) {
  const selected = new Set(selection);
  const result: number[] = [];
  for (let i=0; i<mesh.segmentLabels.length; ++i) {
    if (!selected.has(mesh.segmentLabels[i])) continue;
    result.push(i);
    if (result.length > selectionLimit) break;
  }
  return result;
}

function cutGeometry(mesh:MeshData, indices:number[], labels:number[]) {
  if (!indices.length || indices.length !== labels.length) throw new Error("stale");
  const positions = new Float32Array(indices.length * 9);
  const colors = new Float32Array(positions.length);
  const palette = new Map<number,T.Color>();
  for (let i=0;i<indices.length;i++) {
    const id = labels[i];
    if (!palette.has(id)) palette.set(id,new T.Color(segmentColorHex(palette.size)));
    const color = palette.get(id)!;
    for (let j=0;j<3;j++) {
      const index = mesh.faces[indices[i]*3+j]*3;
      const at = i*9+j*3;
      for (let a=0;a<3;a++) positions[at+a] = mesh.vertices[index+a];
      color.toArray(colors,at);
    }
  }
  const geometry = new T.BufferGeometry();
  geometry.setAttribute("position",new T.BufferAttribute(positions,3));
  geometry.setAttribute("color",new T.BufferAttribute(colors,3));
  geometry.rotateX(-Math.PI/2).center();
  geometry.computeBoundingSphere();
  const radius = Math.max(geometry.boundingSphere!.radius,.00001);
  geometry.scale(1/radius,1/radius,1/radius);
  geometry.computeVertexNormals();
  return {geometry,count:palette.size};
}

export function RegionPreview({request,mesh,close}:{request:PreviewRequest;mesh:MeshData;close:()=>void}) {
  const ref = useRef<HTMLDialogElement>(null);
  const zh = useAppStore(s=>s.language==="zh");
  const economy = useAppStore(s=>s.renderQuality==="economy");
  const [labels,setLabels] = useState<number[]>();
  const [failure,setFailure] = useState("");
  const [before,setBefore] = useState(false);
  const merge = request.selected.length > 1;
  const heading = merge ? (zh ? "合并预览" : "Merge preview") : request.algorithm ? (zh ? "再切预览" : "Re-cut preview") : (zh ? "折角拆分预览" : "Crease preview");
  const indices = useMemo(() => previewFaces(mesh, request.selected), [mesh,request]);
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    let current = true, inFlight = 0;
    const task = window.setTimeout(async () => {
      if (indices.length > selectionLimit) return setFailure("limit");
      try {
        if (!merge) inFlight = sequence = Math.max(Date.now(), sequence + 1);
        const result = merge ? indices.map(()=>request.selected[0]) :
          await invokeTab<number[]>("preview_region_cut",{
            label:request.selected[0], angle:request.angle, algorithm:request.algorithm ?? null, jobId:inFlight,
          });
        if (!current) return;
        if (indices.length && result?.length === indices.length) setLabels(result);
        else setFailure("stale");
      } catch (e) {
        if(current) setFailure(String(e));
      } finally {
        inFlight = 0;
      }
    },0);
    return () => {
      current = false;
      window.clearTimeout(task);
      if (inFlight) void invoke("cancel_region_preview", { jobId:inFlight }).catch(() => {});
      dialog.close();
    };
  },[request,indices,mesh,merge]);
  const model = useMemo(()=>labels ? cutGeometry(mesh,indices,before ? indices.map(i=>mesh.segmentLabels[i]) : labels) : null,[mesh,indices,labels,before]);
  useEffect(()=>()=>model?.geometry.dispose(),[model]);
  const issue = failure.includes("limit") ? (zh ? "选区超过 25 万面，可返回直接编辑" : "Preview supports 250,000 selected faces. Go back to edit directly.") :
    failure.includes("no crease") || failure.includes("no further") ? (zh ? "当前参数未产生新的分区" : "These settings leave the region intact") :
    (zh ? "无法生成预览，请重新选择分区" : "Preview unavailable. Select the regions again.");
  return <dialog ref={ref} className="region-preview" aria-label={heading} onCancel={close}>
    <header><strong>{heading}</strong><button aria-label={zh ? "关闭" : "Close"} onClick={close}><WorkspaceIcon name="close" size={16}/></button></header>
    <div className="cut-stage">
      {model ? <Canvas frameloop="demand" dpr={economy ? 1 : [1,1.5]} camera={{position:[1.45,1.3,3.25],fov:35}}>
        <ambientLight intensity={1.6}/>
        <directionalLight position={[3,6,5]} intensity={2.1}/>
        <mesh geometry={model.geometry}><meshStandardMaterial vertexColors side={T.DoubleSide}/></mesh>
        <OrbitControls enableDamping={false} enablePan={false} minDistance={1.2} maxDistance={9}/>
      </Canvas> : <p role="status">{failure ? issue : zh ? "正在计算预览…" : "Preparing preview…"}</p>}
    </div>
    <footer>
      {model && <><button aria-pressed={before} onClick={()=>setBefore(!before)}>{before ? (zh ? "查看结果" : "Show result") : (zh ? "查看原分区" : "Show original")}</button>
        <span>{model.count}{zh ? " 个分区 · 拖动旋转" : " regions · Drag to orbit"}</span></>}
      <button onClick={close}>{zh ? "返回" : "Back"}</button>
      {model && <button className="cut-apply" onClick={()=>{close();request.apply();}}>{zh ? "应用" : "Apply"}</button>}
    </footer>
  </dialog>;
}
