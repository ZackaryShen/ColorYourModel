import {
  forwardRef,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
} from "react";
import * as T from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { MeshBVH } from "three-mesh-bvh";
import type { MeshData } from "../../types/mesh";
import "./reference.css";
import { useAppStore } from "../../store/appStore";
import { createPreviewGeometry } from "../TexturePreview/previewGeometry";
import {
  connectedSurface,
  estimateGlobeRadius,
  hasEyeRelief,
  pick,
  project,
  selectVisible,
  type Point,
  type FaceProjectionCache,
} from "./referenceGeometry";

import { fitIsolatedMarking, type MarkingFit } from "./isolatedMarking";
import {
  buildSemanticParts,
  findVisibleSemanticParts,
  paintSemanticMarkers,
  selectSemanticContour,
  thinPartViews,
  type SemanticTopology,
} from "./semanticGeometry";

export type Axes = {
  right: [number, number, number];
  up: [number, number, number];
};
export type Highlight = { faceIndices: number[]; color: string };
export interface LockedView {
  image: string;
  project: (point: [number, number, number]) => Point;
  pickFace: (point: Point) => number | null;
  select: (
    contour: Point[],
    excluded: Set<number>,
    anchor?: Point | null,
    hole?: Point[],
    includeGlobe?: boolean,
  ) => number[];
  fitMarking?: (contour: Point[], faces: number[], eye: Point, excluded: Set<number>, hole: Point[], active: () => boolean) => Promise<MarkingFit | null>;
  hasEyeRelief?: (center: Point, spacing: number) => boolean;
  globeRadius?: (center: Point, extent: number) => number;
  semantic?: {
    image: string;
    shapeGuide?: string;
    parts: ReadonlyMap<number, number[]>;
    selectContour: (contour: Point[], anchor: Point, partIds: number[],
      active?: () => boolean) => Promise<number[]>;
  };
}
export interface ReferenceViewportHandle {
  capture: (mode?: "semantic", active?: () => boolean) => Promise<LockedView>;
}
interface Props {
  mesh: MeshData;
  axes: Axes;
  regions?: Highlight[];
  orbit?: boolean;
  hidden?: Set<number>;
  onPick?: (faceIndex: number, point: [number, number, number]) => void;
  onError?: (message: string) => void;
}
const neutral = new T.Color("#dcdfdf");

export const ReferenceViewport = forwardRef<ReferenceViewportHandle, Props>(
  function ReferenceViewport(props, ref) {
    const host = useRef<HTMLDivElement>(null);
    const latest = useRef(props);
    latest.current = props;
    const api = useRef<{
      capture: ReferenceViewportHandle["capture"];
      paint: (regions: Highlight[]) => void;
      orbit: (enabled: boolean) => void;
    } | null>(null);
    const localHidden = useAppStore((s) => s.hiddenSegments);
    const hidden = props.hidden ?? localHidden;
    useImperativeHandle(
      ref,
      () => ({
        capture(mode, active) {
          if (!api.current) throw Error("3D view is unavailable");
          return api.current.capture(mode, active);
        },
      }),
      [],
    );
    useLayoutEffect(() => {
      const el = host.current!;
      let renderer: T.WebGLRenderer;
      try {
        renderer = new T.WebGLRenderer({
          antialias: true,
          preserveDrawingBuffer: true,
        });
      } catch (e) {
        latest.current.onError?.(String(e));
        return;
      }
      const canvas = renderer.domElement;
      el.appendChild(canvas);
      const { mesh, axes } = props;
      const ids: number[] = [],
        indices: number[] = [];
      for (let i = 0; i < mesh.faceCount; i++) {
        if (hidden.has(mesh.segmentLabels[i])) continue;
        ids.push(i);
        indices.push(
          mesh.faces[i * 3],
          mesh.faces[i * 3 + 1],
          mesh.faces[i * 3 + 2],
        );
      }
      if (!ids.length) {
        latest.current.onError?.("No visible faces");
        renderer.dispose();
        canvas.remove();
        return;
      }
      const geometry = createPreviewGeometry(mesh.vertices, indices);
      // Indirect traversal preserves the original face order for editing and undo.
      const bvhOptions = { indirect: true, maxLeafTris: 10 };
      const tree = new MeshBVH(geometry, bvhOptions);
      const color = new T.BufferAttribute(new Float32Array(ids.length * 9), 3);
      geometry.setAttribute("color", color);
      const material = new T.MeshStandardMaterial({
        vertexColors: true,
        roughness: 1,
        side: T.DoubleSide,
      });
      const neutralMaterial = new T.MeshStandardMaterial({
        color: neutral,
        roughness: 1,
        side: T.DoubleSide,
      });
      const object = new T.Mesh(geometry, material);
      const scene = new T.Scene();
      scene.background = new T.Color("#343c46");
      scene.add(object, new T.HemisphereLight(0xffffff, 0x747e91, 1.55));
      const light = new T.DirectionalLight(0xffffff, 1.9);
      scene.add(light);
      const sphere = geometry.boundingSphere!;
      const extent = Math.max(sphere.radius * 1.1, 0.001);
      const camera = new T.OrthographicCamera(
        -extent,
        extent,
        extent,
        -extent,
        extent * 0.01,
        extent * 50,
      );
      const direction = new T.Vector3(...axes.right)
        .cross(new T.Vector3(...axes.up))
        .normalize();
      camera.up.fromArray(axes.up);
      camera.position
        .copy(sphere.center)
        .addScaledVector(direction, extent * 4);
      const controls = new OrbitControls(camera, canvas);
      controls.target.copy(sphere.center);
      controls.enabled = props.orbit ?? true;
      controls.update();
      const renderFrom = (view: T.OrthographicCamera) => {
        light.position
          .copy(view.position)
          .addScaledVector(view.up, extent * 2);
        light.target.position.copy(controls.target);
        light.target.updateMatrixWorld();
        renderer.render(scene, view);
      };
      const draw = () => renderFrom(camera);
      const resize = () => {
        const side = Math.min(
          900,
          Math.max(
            32,
            Math.round(
              Math.min(el.clientWidth, el.clientHeight) *
                Math.min(window.devicePixelRatio || 1, 2),
            ),
          ),
        );
        renderer.setSize(side, side, false);
        draw();
      };
      const observer = new ResizeObserver(resize);
      observer.observe(el);
      controls.addEventListener("change", draw);
      const reverse = new Map(ids.map((id, i) => [id, i]));
      let semanticTopology: SemanticTopology | undefined;
      function paint(regions: Highlight[]) {
        for (let i = 0; i < color.count; i++)
          color.setXYZ(i, neutral.r, neutral.g, neutral.b);
        for (const region of regions) {
          const c = new T.Color(region.color);
          for (const face of region.faceIndices) {
            const local = reverse.get(face);
            if (local === undefined) continue;
            for (let j = 0; j < 3; j++)
              color.setXYZ(local * 3 + j, c.r, c.g, c.b);
          }
        }
        color.needsUpdate = true;
        draw();
      }
      function captureShapeGuide() {
        const views = thinPartViews(mesh.bbox, mesh.vertices);
        if (!views) return undefined;
        const guide = document.createElement("canvas");
        const side = Math.min(canvas.width, 480);
        guide.width = side * views.length;
        guide.height = side;
        const context = guide.getContext("2d");
        if (!context) return undefined;
        const isolated = new T.OrthographicCamera(-extent, extent, extent, -extent, extent * 0.01, extent * 50);
        object.material = neutralMaterial;
        try {
          for (const [index, { direction, up }] of views.entries()) {
            isolated.up.copy(up);
            isolated.position.copy(sphere.center).addScaledVector(direction, extent * 4);
            isolated.lookAt(sphere.center);
            renderFrom(isolated);
            context.drawImage(canvas, side * index, 0, side, side);
          }
          return guide.toDataURL("image/jpeg", 0.92);
        } finally {
          object.material = material;
          draw();
        }
      }
      api.current = {
        orbit: (enabled) => {
          controls.enabled = enabled;
        },
        paint,
        async capture(mode, active = () => true) {
          const locked = camera.clone();
          locked.updateMatrixWorld();
          const image = await new Promise<string>((resolve, reject) => {
            object.material = neutralMaterial;
            draw();
            try {
              canvas.toBlob((blob) => {
                if (!blob) {
                  reject(Error("Could not capture the model view"));
                  return;
                }
                const reader = new FileReader();
                reader.onload = () => resolve(String(reader.result));
                reader.onerror = () => reject(Error("Could not read the model view"));
                reader.readAsDataURL(blob);
              }, "image/jpeg", 0.9);
            } finally {
              object.material = material;
              if (latest.current.regions?.length) draw();
            }
          });
          let cache: FaceProjectionCache | undefined;
          const depth = (p: Point) => {
            const hit = pick(tree, locked, p);
            return hit ? (-hit.distance * locked.zoom) / (locked.right - locked.left) : null;
          };
          const pickFace = (p: Point) => {
            const i = pick(tree, locked, p)?.faceIndex;
            return i == null ? null : ids[i];
          };
          let semantic: LockedView["semantic"];
          if (mode === "semantic") {
            const topology = semanticTopology ??= await buildSemanticParts(
              mesh.faces, mesh.vertices.length / 3, ids, active,
            );
            const markers = await findVisibleSemanticParts(topology, pickFace, active);
            const parts = new Map(markers.map(({ id }) => [id, topology.parts.get(id)!]));
            const marked = await paintSemanticMarkers(image, markers);
            if (!active()) throw new DOMException("Semantic capture cancelled", "AbortError");
            semantic = {
              image: marked,
              shapeGuide: parts.size === 1 && topology.parts.size === 1 && ids.length === mesh.faceCount
                ? captureShapeGuide() : undefined,
              parts,
              selectContour(contour, anchor, partIds, selecting = active) {
                cache ??= {
                  centers: new Float64Array(ids.length * 2).fill(NaN),
                  visibility: new Uint8Array(ids.length),
                };
                return selectSemanticContour(mesh, { faceToPart: topology.faceToPart, parts },
                  geometry, tree, ids, locked, contour, anchor, partIds, selecting, cache);
              },
            };
          }
          return {
            image,
            semantic,
            project: (p) => project(new T.Vector3(...p), locked),
            pickFace,
            hasEyeRelief: (center, spacing) => hasEyeRelief(center, spacing, depth),
            globeRadius: (center, range) => estimateGlobeRadius(center, range, depth),
            fitMarking: (contour, faces, eye, excluded, hole, active) => fitIsolatedMarking(
              contour, faces, eye,
              async (window, seed) => {
                const visible: number[] = [];
                let lastPaint = performance.now();
                for (let start = 0; start < ids.length; start += 4096) {
                  if (!active()) return [];
                  visible.push(...selectVisible(geometry, tree, ids, locked, window, excluded, hole,
                    cache, start, Math.min(start + 4096, ids.length)));
                  if (performance.now() - lastPaint > 12) {
                    await new Promise(resolve => setTimeout(resolve, 0));
                    lastPaint = performance.now();
                  }
                }
                return active() ? connectedSurface(mesh, visible, seed) : [];
              },
              (face) => {
                const center = new T.Vector3();
                for (let i = 0; i < 3; i++) {
                  const k = 3 * mesh.faces[3 * face + i];
                  center.x += mesh.vertices[k];
                  center.y += mesh.vertices[k + 1];
                  center.z += mesh.vertices[k + 2];
                }
                return project(center.multiplyScalar(1 / 3), locked);
              },
            ),
            select: (contour, excluded, anchor, hole, includeGlobe = false) => {
              cache ??= {
                centers: new Float64Array(ids.length * 2).fill(NaN),
                visibility: new Uint8Array(ids.length),
              };
              // A centre ray often hits a separate eyeball. The surrounding cheek
              // supplies the patch; add the eyeball island only on explicit inclusion.
              const hit = includeGlobe && anchor ? pick(tree, locked, anchor)?.faceIndex : null;
              return connectedSurface(
                mesh,
                selectVisible(
                  geometry,
                  tree,
                  ids,
                  locked,
                  contour,
                  excluded,
                  hole,
                  cache,
                ),
                hit == null ? null : ids[hit],
                includeGlobe,
              );
            },
          };
        },
      };
      let start: [number, number] = [0, 0];
      const down = (e: PointerEvent) => {
        start = [e.clientX, e.clientY];
      };
      const up = (e: PointerEvent) => {
        if (
          !latest.current.onPick ||
          e.button !== 0 ||
          Math.hypot(start[0] - e.clientX, start[1] - e.clientY) > 4
        )
          return;
        const box = canvas.getBoundingClientRect();
        const hit = pick(tree, camera, [
          (e.clientX - box.left) / box.width,
          (e.clientY - box.top) / box.height,
        ]);
        if (hit?.faceIndex != null)
          latest.current.onPick(
            ids[hit.faceIndex],
            hit.point.toArray() as [number, number, number],
          );
      };
      canvas.addEventListener("pointerdown", down);
      canvas.addEventListener("pointerup", up);
      resize();
      paint(latest.current.regions ?? []);
      return () => {
        api.current = null;
        observer.disconnect();
        controls.dispose();
        canvas.removeEventListener("pointerdown", down);
        canvas.removeEventListener("pointerup", up);
        geometry.dispose();
        material.dispose();
        neutralMaterial.dispose();
        renderer.dispose();
        renderer.forceContextLoss();
        canvas.remove();
      };
    }, [props.mesh, props.axes, hidden]);
    useLayoutEffect(
      () => api.current?.paint(props.regions ?? []),
      [props.regions],
    );
    useLayoutEffect(
      () => api.current?.orbit(props.orbit ?? true),
      [props.orbit],
    );
    return (
      <div
        ref={host}
        className="reference-viewport"
        style={{
          width: "100%",
          height: "100%",
          minHeight: 180,
          display: "grid",
          placeItems: "center",
          overflow: "hidden",
        }}
      />
    );
  },
);
