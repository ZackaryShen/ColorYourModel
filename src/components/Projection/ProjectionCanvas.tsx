import { forwardRef, useImperativeHandle, useLayoutEffect, useRef } from "react";
import * as T from "three";
import type { MeshBVH } from "three-mesh-bvh";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { createPreviewGeometry, writePreviewColors } from "../TexturePreview/previewGeometry";
import type { MeshData } from "../../types/mesh";
import { clampProjectionWidth, type Axis, type Params, type SourcePreview } from "./projection";
import { projectorMaterial, setProjectionGeometry, setProjectionUniforms } from "./projectorMaterial";
import { projectionFrame, hitFrame, rotationDelta } from "./projectionFrame";

export type Gesture = "move" | "scale" | "rotate" | "orbit";
export interface ProjectionPlacement {
  resetView: () => void;
  canPlaceAt: (x: number, y: number) => boolean;
  placeAt: (x: number, y: number) => boolean;
}
interface Props {
  model: MeshData;
  hidden: Set<number>;
  params: Params;
  placed: boolean;
  autoPlace: boolean;
  source: SourcePreview | null;
  result: MeshData | null;
  showBaked: boolean;
  previewLabel: string;
  gesture: Gesture;
  onTransform: (update: Partial<Params>, place?: boolean) => void;
  onDraw: (result: MeshData) => void;
  onError: (message: string) => void;
}

function visibleGeometry(mesh: MeshData, hidden: Set<number>, whole: boolean) {
  const geometry = createPreviewGeometry(mesh.vertices, mesh.faces);
  writePreviewColors(geometry, mesh.faceColors);
  if (!whole && hidden.size) {
    const visible = [];
    for (let i = 0; i < mesh.faceCount; ++i) {
      if (!hidden.has(mesh.segmentLabels[i])) visible.push(i * 3, i * 3 + 1, i * 3 + 2);
    }
    geometry.setIndex(visible);
  }
  return geometry;
}

type Frame = ReturnType<typeof projectionFrame>;

function drawFrame(ctx: CanvasRenderingContext2D, frame: Frame, accent: string, contrast: string) {
  const { corners, top, knob } = frame;
  ctx.beginPath();
  corners.forEach(({ x, y }, i) => i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y));
  ctx.closePath();
  ctx.moveTo(top.x, top.y);
  ctx.lineTo(knob.x, knob.y);
  ctx.lineWidth = 3;
  ctx.strokeStyle = contrast;
  ctx.stroke();
  ctx.lineWidth = 1.5;
  ctx.strokeStyle = accent;
  ctx.stroke();
  ctx.fillStyle = contrast;
  for (const { x, y } of corners) {
    ctx.fillRect(x - 4.5, y - 4.5, 9, 9);
    ctx.strokeRect(x - 4.5, y - 4.5, 9, 9);
  }
  ctx.translate(knob.x, knob.y);
  ctx.beginPath();
  ctx.arc(0, 0, 10, 0, Math.PI * 2);
  ctx.fill();
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(0, 0, 5, -Math.PI, Math.PI * .78);
  ctx.moveTo(-5, -4);
  ctx.lineTo(-5, 0);
  ctx.lineTo(-1, 0);
  ctx.stroke();
}

function mount(host: HTMLDivElement, latest: () => Props) {
  const renderer = new T.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const canvas = renderer.domElement;
  canvas.setAttribute("aria-label", latest().previewLabel);
  const overlay = document.createElement("canvas");
  overlay.className = "projection-scale-overlay";
  overlay.hidden = true;
  overlay.setAttribute("aria-hidden", "true");
  host.append(canvas, overlay);
  const overlayContext = overlay.getContext("2d");
  let editFrame: Frame | null = null;
  const styles = getComputedStyle(host);

  const { model, params } = latest();
  const box = new T.Box3(new T.Vector3(...model.bbox.min), new T.Vector3(...model.bbox.max));
  const center = box.getCenter(new T.Vector3());
  const extent = Math.max(box.getSize(new T.Vector3()).length() * 0.57, 0.001);
  const toward = new T.Vector3(...params.right).cross(new T.Vector3(...params.up)).normalize();
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, extent * 0.01, extent * 12);
  // A snapped pole or rolled gizmo view has its own screen-up direction.
  // Keep it on entry; ordinary upright views continue to orbit around model Z.
  if (Math.abs(toward.z) > 0.99999 || Math.abs(params.right[2]) > 0.00001 || params.up[2] < 0) {
    camera.up.fromArray(params.up);
  } else {
    camera.up.set(0, 0, 1);
  }
  camera.position.copy(center).addScaledVector(toward, extent * 4);
  const controls = new OrbitControls(camera, canvas);
  controls.target.copy(center);
  controls.update();
  controls.saveState();

  const scene = new T.Scene();
  const projected = new T.Mesh(new T.BufferGeometry(), projectorMaterial());
  const converted = new T.Mesh(new T.BufferGeometry(), projectorMaterial());
  scene.add(projected, converted);
  let frame = 0;
  let autoPlaced = false;
  let tree: MeshBVH | null = null;
  function draw() {
    frame = 0;
    const p = latest();
    const w = host.clientWidth,
      h = host.clientHeight;
    if (!w || !h || renderer.getContext().isContextLost()) return;
    renderer.setSize(w, h, false);
    const aspect = w / h;
    const halfHeight = extent / Math.min(aspect, 1);
    camera.left = -halfHeight * aspect;
    camera.right = -camera.left;
    camera.top = halfHeight;
    camera.bottom = -halfHeight;
    camera.updateProjectionMatrix();
    if (p.autoPlace && !autoPlaced && !p.placed && p.source && p.params.mode === "local") {
      autoPlaced = true;
      // The projector only needs the visible surface's screen coordinates.
      // First try the screen centre, then a visible face near it for hollow
      // or off-centre models. Both use the same first hit as a manual click.
      if (!placeNdc(0, 0)) {
        const g = projected.geometry;
        const pos = g.getAttribute("position");
        let best = Infinity;
        const nearest = new T.Vector3(),
          point = new T.Vector3(),
          corner = new T.Vector3();
        const count = g.index?.count ?? pos.count;
        for (let i = 0; i < count; i += 3) {
          point.set(0, 0, 0);
          for (let k = i; k < i + 3; ++k) {
            point.add(corner.fromBufferAttribute(pos, g.index?.getX(k) ?? k));
          }
          point.multiplyScalar(1 / 3).project(camera);
          const d = point.x * point.x + point.y * point.y;
          if (Math.abs(point.x) <= 1 && Math.abs(point.y) <= 1 && d < best) {
            best = d;
            nearest.copy(point);
          }
        }
        if (Number.isFinite(best)) placeNdc(nearest.x, nearest.y);
      }
    }
    converted.visible = p.showBaked && !!p.result;
    projected.visible = !converted.visible;
    const u = projected.material.uniforms;
    u.hasImage.value = !!u.image.value && (p.placed || p.params.mode === "whole");
    renderer.render(scene, camera);
    if (overlayContext) {
      const image = p.source;
      const showFrame =
        p.gesture !== "orbit" && p.params.mode === "local" && p.placed && image !== null && p.params.widthMm > 0;
      overlay.hidden = !showFrame;
      editFrame = null;
      if (showFrame) {
        const pixelRatio = renderer.getPixelRatio();
        if (overlay.width !== canvas.width || overlay.height !== canvas.height) {
          overlay.width = canvas.width;
          overlay.height = canvas.height;
        }
        overlayContext.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
        overlayContext.clearRect(0, 0, w, h);
        editFrame = projectionFrame(camera, p.params, image.width / image.height, w, h);
        drawFrame(overlayContext, editFrame, styles.getPropertyValue("--accent"), styles.getPropertyValue("--on-accent"));
      }
    }
    if (converted.visible && p.result) p.onDraw(p.result);
  }
  const redraw = () => {
    if (!frame) frame = requestAnimationFrame(draw);
  };
  const resize = new ResizeObserver(redraw);
  resize.observe(host);
  controls.addEventListener("change", redraw);

  const ray = new T.Raycaster();
  function placement(point: T.Vector3) {
    return {
      anchor: point.toArray() as Axis,
      right: new T.Vector3().setFromMatrixColumn(camera.matrixWorld, 0).toArray() as Axis,
      up: new T.Vector3().setFromMatrixColumn(camera.matrixWorld, 1).toArray() as Axis,
    };
  }
  function hitNdc(x: number, y: number) {
    ray.setFromCamera(new T.Vector2(x, y), camera);
    // The projection mesh uses model coordinates directly, like the BVH.
    return tree?.raycastFirst(ray.ray, T.DoubleSide)?.point;
  }
  function placeNdc(x: number, y: number) {
    const point = hitNdc(x, y);
    if (!point) return false;
    latest().onTransform(placement(point), true);
    return true;
  }
  function hitAt(x: number, y: number) {
    const r = canvas.getBoundingClientRect();
    if (x < r.left || y < r.top || x >= r.right || y >= r.bottom) return;
    return hitNdc((2 * (x - r.left)) / r.width - 1, 1 - (2 * (y - r.top)) / r.height);
  }
  function placeAt(x: number, y: number) {
    const point = hitAt(x, y);
    if (!point) return false;
    latest().onTransform(placement(point), true);
    return true;
  }
  const pointer = (e: PointerEvent) => {
    const r = canvas.getBoundingClientRect();
    ray.setFromCamera(
      new T.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, 1 - ((e.clientY - r.top) / r.height) * 2),
      camera,
    );
  };
  function screenPoint(e: PointerEvent) {
    const rect = canvas.getBoundingClientRect();
    return new T.Vector2(e.clientX - rect.left, e.clientY - rect.top);
  }
  let drag: {
    id: number;
    pointer: T.Vector2;
    p: Params;
    mode: Gesture;
    plane: T.Plane;
    start: T.Vector3;
    frame: Frame | null;
    handle?: T.Vector2;
    pendingClick: boolean;
  } | null = null;

  function down(e: PointerEvent) {
    const v = latest();
    if (drag || e.altKey || e.button !== 0 || v.params.mode !== "local" || v.gesture === "orbit" || !v.source) return;
    const mouse = screenPoint(e);
    const target = editFrame && hitFrame(editFrame, mouse);
    const mode = target && target.mode !== "move" ? target.mode : v.gesture;
    const hit = hitAt(e.clientX, e.clientY);
    if (!target && !hit) return;
    e.stopImmediatePropagation();
    canvas.setPointerCapture(e.pointerId);
    const p = { ...v.params };
    // A drag inside the decal keeps the grabbed point under the pointer.
    // A simple click there still repositions its centre on the surface.
    const pendingClick = mode === "move" && !!target && !!hit;
    if (hit && (!v.placed || (mode === "move" && !target))) {
      Object.assign(p, placement(hit));
      v.onTransform({ anchor: p.anchor, right: p.right, up: p.up }, true);
    }
    pointer(e);
    const plane = new T.Plane().setFromNormalAndCoplanarPoint(
      camera.getWorldDirection(new T.Vector3()), new T.Vector3(...p.anchor),
    );
    drag = {
      id: e.pointerId, pointer: mouse, p, mode, plane,
      start: ray.ray.intersectPlane(plane, new T.Vector3())!,
      frame: editFrame, pendingClick,
      handle: target?.mode === "scale" ? target.handle : undefined,
    };
    canvas.style.cursor = mode === "scale" ? "nwse-resize" : "grabbing";
  }
  function move(e: PointerEvent) {
    const mouse = screenPoint(e);
    if (!drag || e.pointerId !== drag.id) {
      const target = editFrame && hitFrame(editFrame, mouse);
      canvas.style.cursor = target?.mode === "scale" ? "nwse-resize"
        : target?.mode === "rotate" ? "grab" : target && latest().gesture === "move" ? "move" : "";
      return;
    }
    e.stopImmediatePropagation();
    if (drag.pendingClick && mouse.distanceToSquared(drag.pointer) < 9) return;
    drag.pendingClick = false;
    const params = drag.p;
    const delta = mouse.clone().sub(drag.pointer);
    if (drag.mode === "move") {
      pointer(e);
      const point = ray.ray.intersectPlane(drag.plane, new T.Vector3());
      if (point) latest().onTransform({
        anchor: point.sub(drag.start).add(new T.Vector3(...params.anchor)).toArray() as Axis,
      });
    } else if (drag.mode === "scale") {
      const handle = drag.handle;
      const ratio = handle && handle.lengthSq() > 4
        ? 1 + delta.dot(handle) / handle.lengthSq()
        : Math.exp(delta.x / 120);
      latest().onTransform({ widthMm: clampProjectionWidth(params.widthMm * ratio) });
    } else if (drag.mode === "rotate") {
      const turn = drag.frame && drag.pointer.distanceToSquared(drag.frame.center) > 36
        ? rotationDelta(drag.frame, drag.pointer, mouse)
        : delta.x - delta.y;
      latest().onTransform({ rotationDeg: ((params.rotationDeg + turn + 540) % 360 + 360) % 360 - 180 });
    }
  }
  function up(e: PointerEvent) {
    if (drag?.id === e.pointerId) {
      if (e.type === "pointerup" && drag.pendingClick) placeAt(e.clientX, e.clientY);
      drag = null;
      canvas.style.cursor = "";
      e.stopImmediatePropagation();
    }
  }
  const lost = (e: Event) => {
    e.preventDefault();
    latest().onError("WebGL context lost");
  };
  const restored = () => {
    latest().onError("");
    redraw();
  };
  canvas.addEventListener("pointerdown", down, true);
  canvas.addEventListener("pointermove", move, true);
  canvas.addEventListener("pointerup", up, true);
  canvas.addEventListener("pointercancel", up, true);
  canvas.addEventListener("lostpointercapture", up, true);
  canvas.addEventListener("webglcontextlost", lost);
  canvas.addEventListener("webglcontextrestored", restored);
  redraw();
  return {
    projected,
    converted,
    placeAt,
    resetView: () => controls.reset(),
    canPlaceAt: (x: number, y: number) => !!hitAt(x, y),
    setTree(value: MeshBVH | null) {
      tree = value;
    },
    redraw,
    dispose() {
      resize.disconnect();
      controls.dispose();
      cancelAnimationFrame(frame);
      canvas.removeEventListener("pointerdown", down, true);
      canvas.removeEventListener("pointermove", move, true);
      canvas.removeEventListener("pointerup", up, true);
      canvas.removeEventListener("pointercancel", up, true);
      canvas.removeEventListener("lostpointercapture", up, true);
      canvas.removeEventListener("webglcontextlost", lost);
      canvas.removeEventListener("webglcontextrestored", restored);
      projected.geometry.dispose();
      converted.geometry.dispose();
      projected.material.dispose();
      projected.material.uniforms.occluders.value.dispose();
      converted.material.uniforms.occluders.value.dispose();
      converted.material.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
      canvas.remove();
      overlay.remove();
    },
  };
}

export const ProjectionCanvas = forwardRef<ProjectionPlacement, Props>(function ProjectionCanvas(props, ref) {
  const latest = useRef(props);
  latest.current = props;
  const host = useRef<HTMLDivElement>(null);
  const scene = useRef<ReturnType<typeof mount> | null>(null);
  useImperativeHandle(
    ref,
    () => ({
      resetView: () => scene.current?.resetView(),
      canPlaceAt: (x, y) => scene.current?.canPlaceAt(x, y) ?? false,
      placeAt: (x, y) => scene.current?.placeAt(x, y) ?? false,
    }),
    [],
  );
  useLayoutEffect(() => {
    try {
      scene.current = mount(host.current!, () => latest.current);
    } catch (e) {
      latest.current.onError(String(e));
    }
    return () => {
      scene.current?.dispose();
      scene.current = null;
    };
  }, []);
  useLayoutEffect(() => {
    const s = scene.current;
    if (!s) return;
    s.projected.geometry.dispose();
    s.projected.geometry = visibleGeometry(props.model, props.hidden, props.params.mode === "whole");
    s.setTree(
      setProjectionGeometry(s.projected.material, s.projected.geometry, props.params.mode === "local"),
    );
    s.redraw();
  }, [props.model, props.hidden, props.params.mode]);
  useLayoutEffect(() => {
    const s = scene.current;
    if (!s) return;
    s.converted.geometry.dispose();
    s.converted.geometry = props.result
      ? visibleGeometry(props.result, props.hidden, props.params.mode === "whole")
      : new T.BufferGeometry();
    s.redraw();
  }, [props.result, props.hidden, props.params.mode]);
  useLayoutEffect(() => {
    const s = scene.current;
    if (!s || !props.source) return;
    const { pixels, width, height } = props.source;
    const texture = new T.DataTexture(pixels, width, height, T.RGBAFormat);
    texture.flipY = false;
    texture.colorSpace = T.SRGBColorSpace;
    texture.magFilter = texture.minFilter = T.NearestFilter;
    texture.generateMipmaps = false;
    const wrap =
      props.params.mode === "local"
        ? T.ClampToEdgeWrapping
        : props.params.mirror
          ? T.MirroredRepeatWrapping
          : T.RepeatWrapping;
    texture.wrapS = texture.wrapT = wrap;
    texture.needsUpdate = true;
    s.projected.material.uniforms.image.value = texture;
    s.redraw();
    return () => {
      texture.dispose();
      s.projected.material.uniforms.image.value = null;
      s.redraw();
    };
  }, [props.source, props.params.mode, props.params.mirror]);
  useLayoutEffect(() => {
    const s = scene.current;
    if (!s) return;
    setProjectionUniforms(
      s.projected.material,
      props.params,
      props.source ? props.source.width / props.source.height : 1,
    );
    s.redraw();
  }, [props.params, props.source, props.placed, props.gesture, props.showBaked]);
  return <div className="projection-stage" data-gesture={props.params.mode === "local" ? props.gesture : "orbit"} ref={host} />;
});
