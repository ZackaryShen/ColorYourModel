import { useFrame, useThree } from "@react-three/fiber";
import { useCallback, useLayoutEffect, useMemo, useRef, type RefObject } from "react";
import { Matrix4, Vector3, type Mesh } from "three";
import { useAppStore } from "../../store/appStore";
import { TraceCanvas, type Guide, type Waiting } from "./traceCanvas";
import { PaintTool } from "../../types/mesh";
import { optimizedViewport } from "../../utils/performanceMode";
type Cursor = { position: Vector3; normal: Vector3 };
interface Options {
  mesh: RefObject<Mesh>;
  cursor: RefObject<Cursor>;
  preview: RefObject<Guide>;
  pending: RefObject<Waiting>;
  enabled: boolean;
  gradient: boolean;
  radius: number;
  color: number[];
}

const svg = "http://www.w3.org/2000/svg";
type BrushUpdate = "stroke" | "cancel";

// A small SVG keeps the tip sharp at any display scale. The full-size drawing
// surface is only allocated for a gradient, never for ordinary hover or paint.
function makeCursor() {
  const root = document.createElementNS(svg, "svg");
  root.setAttribute("aria-hidden", "true");
  root.style.cssText =
    "position:absolute;left:0;top:0;width:1px;height:1px;overflow:visible;pointer-events:none;transform-origin:0 0;visibility:hidden";
  const ellipses = ["#0b111bad", "#fffffff2"].map((stroke, index) => {
    const edge = document.createElementNS(svg, "ellipse");
    edge.setAttribute("fill", "none");
    edge.setAttribute("stroke", stroke);
    edge.setAttribute("stroke-width", index ? "1.2" : "3.2");
    root.appendChild(edge);
    return edge;
  });
  const dot = document.createElementNS(svg, "circle");
  dot.setAttribute("r", "2.2");
  dot.setAttribute("stroke", "white");
  dot.setAttribute("stroke-width", "1");
  root.appendChild(dot);
  return { root, ellipses, dot };
}

// WebKit can keep delivering input while animation callbacks stall. After
// two 60 Hz frames only a new, visible stroke sample may catch up the trace.
export function createBrushFrames(draw: () => void) {
  const maxWait = 2000 / 60;
  let frame: number | null = null;
  let deadline = 0;
  return {
    request(source?: BrushUpdate) {
      if (source === "cancel" && optimizedViewport && !document.hidden) {
        // Reconcile pending commits immediately, even if WebKit has stalled.
        draw();
        deadline = performance.now() + maxWait;
        return;
      }
      if (frame === null) {
        deadline = performance.now() + maxWait;
        frame = requestAnimationFrame(() => {
          frame = null;
          draw();
        });
      } else if (source === "stroke" && optimizedViewport && performance.now() >= deadline && !document.hidden) {
        // Keep the outstanding callback for the final sample or a deferred slice.
        draw();
        deadline = performance.now() + maxWait;
      }
    },
    cancel() {
      if (frame !== null) cancelAnimationFrame(frame);
      frame = null;
    },
  };
}

// Cursor motion and a live brush trace are screen overlays. They should
// never require a new draw of the model. Reproject on camera frames too.
export function useBrushOverlay(options: Options) {
  const { gl, camera, size } = useThree();
  const draw = useRef<(() => void) | null>(null);
  const frames = useMemo(() => createBrushFrames(() => draw.current?.()), []);
  const refresh = useCallback((source?: BrushUpdate) => {
    if (draw.current) frames.request(source);
  }, [frames]);
  const { mesh, cursor, preview, pending, enabled, gradient, radius, color } = options;
  const quality = useAppStore((s) => (gradient ? s.renderQuality : "economy"));
  const settings = useRef({ radius, color });
  useLayoutEffect(() => {
    settings.current = { radius, color };
    refresh();
  }, [radius, color, refresh]);

  useLayoutEffect(() => {
    const parent = gl.domElement.parentElement;
    if (!enabled || !parent) return;
    const tip = makeCursor();
    parent.appendChild(tip.root);
    const view = new Matrix4(),
      clip = new Matrix4();
    const p = new Vector3(),
      n = new Vector3();
    const traces = new TraceCanvas(parent, tip.root, size.width, size.height, gl.getPixelRatio(), quality, refresh);

    draw.current = () => {
      const model = mesh.current;
      const live = gradient ? preview.current : null;
      const hit = cursor.current;
      if (!model || !hit) tip.root.style.visibility = "hidden";
      if (!model) return;
      view.multiplyMatrices(camera.matrixWorldInverse, model.matrixWorld);
      clip.multiplyMatrices(camera.projectionMatrix, view);
      const pixels = (camera.projectionMatrix.elements[5] * size.height) / 2;
      if (gradient)
        traces.update(
          live?.tool === PaintTool.Brush ? live : null,
          pending.current,
          model,
          clip,
          pixels,
          camera.projectionMatrix.elements[15] === 1
        );
      if (hit) {
        p.copy(hit.position).applyMatrix4(clip);
        n.copy(hit.normal).transformDirection(view);
        const r = settings.current.radius * pixels;
        tip.root.style.transform = `translate(${((1 + p.x) * size.width) / 2}px,${((1 - p.y) * size.height) / 2}px) rotate(${Math.atan2(n.x, n.y)}rad)`;
        tip.root.style.visibility = "visible";
        const ink = live?.stops[live.points.length > 1 ? live.stops.length - 1 : 0] ?? settings.current.color;
        tip.dot.setAttribute("fill", `rgb(${ink[0]},${ink[1]},${ink[2]})`);
        tip.dot.style.visibility = r >= 6 ? "inherit" : "hidden";
        for (const edge of tip.ellipses) {
          edge.setAttribute("rx", String(Math.max(1, r)));
          edge.setAttribute("ry", String(Math.max(0.55, r * Math.abs(n.z))));
        }
      }
    };
    refresh();
    return () => {
      frames.cancel();
      draw.current = null;
      traces.dispose();
      tip.root.remove();
    };
  }, [mesh, cursor, preview, pending, enabled, gradient, quality, gl, camera, size, refresh, frames]);
  useFrame(() => {
    if (cursor.current || preview.current || pending.current?.size) refresh();
  });
  return refresh;
}
