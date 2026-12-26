import { useLassoDraft } from "./useLassoDraft";
import { optimizedViewport } from "../../utils/performanceMode";
import { selectRegion } from "../../store/regionSelection";
import { releaseBlocks } from "./renderShell";
import { adjacentFaces, buildLassoIndex, type LassoIndex } from "./lassoIndex";
import { useBrushShells } from "./useBrushShells";
import { useBrushOverlay } from "./useBrushOverlay";
import { applyRefinedBrush } from "./gradientRefinement";
import { Welcome } from "../Welcome/Welcome";
import { faceSeed } from "../../utils/faceSeed";
import { commandForKey } from "../../utils/shortcuts";
import { listenViewportKeydown } from "../../utils/viewportKeyboard";
import { invokeTab, invokeViewportPaint, isCurrentTabResult, captureTabOwnership, isCurrentTabOwnership, type PackedPaint } from "../../utils/tabCommand";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { OrbitControls } from "@react-three/drei";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { useAppStore } from "../../store/appStore";
import { useMesh } from "../../hooks/useMesh";
import { usePaintTool, MANUAL_SEGMENT_OFFSET } from "../../hooks/usePaintTool";
import { usePaintStroke } from "../../hooks/usePaintStroke";
import { useTauriCommand } from "../../hooks/useTauriCommand";
import { registerHistoryScheduler, useUndoRedo, setHistoryApplier } from "../../hooks/useHistory";
import { PaintTool, type HistoryResult, type PaintResult } from "../../types/mesh";
import { log } from "../../utils/logger";
import { PartitionEntry } from "./PartitionEntry";
import { ViewportDisplay } from "./ViewportDisplay";
import { useT } from "../../i18n";
import { resolveSegmentStage } from "../../segmentStages";
import { MeshBVH, type SerializedBVH, computeBoundsTree, disposeBoundsTree, acceleratedRaycast } from "three-mesh-bvh";
import { ViewGizmo } from "./ViewGizmo";
import { isPointerInGizmo } from "./viewGizmoModel";
import { MergeBar } from "./MergeBar";
import { visibleRaycast } from "./visibleRaycast";
import { subscribeColorDrag } from "../ColorPanel/colorDrag";
import { parseColour } from "../ColorPanel/colourMath";
import { studioGround, groundFragment, groundVertex } from "./studioGround";
import { useSurfaceEffects } from "./useSurfaceEffects";
import { outlineClient } from "./outlineClient";
import type { Query } from "./outlineQueries";
import { projectedSize, studioZoom } from "./studioFraming";
import { toggleHiddenLabels } from "../../utils/segmentVisibility";
import { nearestSeedPx, pointerToCanvasPx, seedEraseRadiusPx, type SeedLike } from "../../utils/seedErase";
import { pointerBarrier, registerEditDrain } from "../../utils/pendingEdits";
import { uploadAll, uploadFaces } from "./brushBuffers";
import { createSerialPaintQueue, type PaintJob, type SerialPaintQueue } from "./paintQueue";
import { formatBrushRadius } from "../../utils/brushRadius";
import { isGradientTool } from "../../utils/gradientPaint";
import { GradientGuide } from "./GradientGuide";
import { bindGradientPointer, gradientHit, startGradientGesture, type GradientGesture, type GradientHit, type GradientPaintJob } from "./gradientGesture";


function showPaintResult() {
  const state = useAppStore.getState();
  if (!state.segmentView) return;
  state.setSegmentView(false);
  state.setToast(state.language === "zh" ? "已切换到表面色，可在画布右上角查看分区色。" : "Showing surface colours. Switch back to regions at the top right.");
}

type SegmentStroke = { label?: number; painted: Set<number> };
type ViewportJob = GradientPaintJob | (() => Promise<void>) | { hit: GradientHit; apply: () => Promise<void> };

// Accelerated raycasting via a bounding-volume hierarchy (three-mesh-bvh).
// Patched ONCE at module load. `acceleratedRaycast` falls back to the native
// raycast when `geometry.boundsTree` is absent, so this is safe even before the
// tree is built (iteration 16). `indirect: true` is REQUIRED for our non-indexed
// render geometry: it keeps `geometry.index === null` and reports the ORIGINAL
// triangle order, so `intersection.faceIndex` still equals the backend face
// index (a plain `computeBoundsTree()` would physically reorder the index and
// silently revive the "paint at A, color at B" bug from iteration 14).
THREE.BufferGeometry.prototype.computeBoundsTree = computeBoundsTree;
THREE.BufferGeometry.prototype.disposeBoundsTree = disposeBoundsTree;
THREE.Mesh.prototype.raycast = acceleratedRaycast;

// Theme-aware 3D overlay colours. Paint previews use the swatch directly.
const OVERLAY_COLORS = {
  dark: {
    highlight: 0xffee00,
    outline: 0x76bcff,
    cursor: 0x4bdccd,
    lassoStart: 0x00ff88,
  },
  light: {
    highlight: 0xb45309,
    outline: 0x2868ba,
    cursor: 0x007b83,
    lassoStart: 0x0b8043,
  },
} as const;

/** Subscribes to the theme from inside the R3F tree. zustand does not rely on
 *  React context, so this works across the reconciler boundary. */
function useOverlayColors() {
  const theme = useAppStore((s) => s.theme);
  return theme === "light" ? OVERLAY_COLORS.light : OVERLAY_COLORS.dark;
}

// Shared controls reference — set by ControlsBridge, read by MeshDisplay
let _orbitControls: (THREE.EventDispatcher & {
  object: THREE.Camera;
  enableRotate: boolean;
  enablePan: boolean;
  mouseButtons: { LEFT: number; MIDDLE: number; RIGHT: number };
  target: THREE.Vector3;
  update: () => void;
}) | null = null;

// The editor displays Z-up model coordinates inside a group rotated -90° about X.
export function projectionViewAxes() {
  const camera = _orbitControls?.object;
  const axis = (x: number, y: number, z: number): [number, number, number] => {
    const v = new THREE.Vector3(x, y, z);
    if (camera) v.applyQuaternion(camera.quaternion);
    return [v.x, -v.z, v.y];
  };
  return { right: axis(1, 0, 0), up: axis(0, 1, 0) };
}

// Is Alt key currently held? When held, left-drag rotates the camera even
// while a paint/segment/lasso tool is active (see MeshDisplay Alt handler).
let _altHeld = false;

// Tracks whether the cursor is currently over the model surface. Drives the
// context-sensitive LEFT mapping (paint on model vs rotate on empty space,
// iteration 15, req #1). Module-level so BOTH ControlsBridge (tool change)
// and MeshDisplay (hover change) read the same value — single source of truth.
const overModelRef = { current: false };

// Sentinel for OrbitControls.mouseButtons.LEFT meaning "no orbit action".
// three's onMouseDown falls through to STATE.NONE for any value that is not
// MOUSE.ROTATE/PAN/DOLLY (verified against three-stdlib OrbitControls).
const MOUSE_NONE = -1 as unknown as THREE.MOUSE;

// The segment brush picks the face under the center, so its marker stays
// the same size on screen instead of showing a model-space brush radius.
const SEGMENT_BRUSH_CURSOR = `url("data:image/svg+xml,${encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">
    <circle cx="12" cy="12" r="8" fill="none" stroke="#181818" stroke-width="3"/>
    <circle cx="12" cy="12" r="8" fill="none" stroke="#fff" stroke-width="1.5"/>
    <circle cx="12" cy="12" r="1.5" fill="#fff" stroke="#181818" />
  </svg>`
)}") 12 12, cell`;

// SINGLE OWNER of OrbitControls' mouse-button mapping. View tool: LEFT=rotate.
// Paint-like tools (brush/segment/fill/picker): LEFT = paint when over the
// model, LEFT = rotate when over empty space (so a drag on empty orbits, not
// paints). RIGHT = pan always; MIDDLE = dolly(zoom). Lasso: LEFT disabled
// when over model (our handler places points), LEFT = rotate when over empty
// space (iteration 22: user expects off-model drag to orbit). Alt always forces
// ROTATE regardless of tool (iteration 22 fix: Alt was dead code — _altHeld
// was set but never consumed here).
// Called from the tool-change effect AND the hover-change path so the mapping
// is never stale (iteration 15, req #1).
function applyCameraButtons() {
  const c = _orbitControls;
  if (!c) return;
  const tool = useAppStore.getState().activeTool;
  const over = overModelRef.current;
  // Alt overrides everything: user explicitly wants to rotate.
  if (_altHeld) { c.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN }; return; }
  let left: THREE.MOUSE;
  if (tool === "view") left = THREE.MOUSE.ROTATE;
  else if (tool === "lasso") left = over ? MOUSE_NONE : THREE.MOUSE.ROTATE;
  else left = over ? MOUSE_NONE : THREE.MOUSE.ROTATE;
  c.mouseButtons = { LEFT: left, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
}

// ─── Face Picker Hook (raycaster-based) ─────────────────────────
// Raycasts the mesh and returns the 0-based face (triangle) index under the
// cursor. The NDC is derived purely from the canvas bounding rect, which is
// resolution- and DPR-independent. This removes the GPU pixel-pick fragility
// where the read-back pixel had to exactly match `size * dpr`: whenever
// `rect` (actual canvas bbox) diverged from `size` (R3F parent measure) — HiDPI
// scaling, CSS transforms, a render target created before `size` settled, or a
// dpr change — the read pixel shifted off-cursor and paint landed elsewhere
// ("mouse does not follow"). It reuses the same robust path the lasso tool
// uses (getLocalHit), only keeping the integer face index here.
function useFacePicker(
  meshRef: React.RefObject<THREE.Mesh | null>,
  onFacePicked: (faceId: number) => void
) {
  const { gl, camera } = useThree();
  const raycaster = useMemo(() => {
    const r = new THREE.Raycaster();
    // BVH: return only the nearest hit (we only ever read hits[0]).
    r.firstHitOnly = true;
    return r;
  }, []);

  const pick = useCallback(
    (clientX: number, clientY: number) => {
      const mesh = meshRef.current;
      if (!mesh) return;
      const rect = gl.domElement.getBoundingClientRect();
      const mouse = new THREE.Vector2(
        ((clientX - rect.left) / rect.width) * 2 - 1,
        -((clientY - rect.top) / rect.height) * 2 + 1
      );
      raycaster.setFromCamera(mouse, camera);
      const hits = visibleRaycast(raycaster, mesh);
      if (hits.length === 0 || hits[0].faceIndex == null) return;
      onFacePicked(hits[0].faceIndex);
    },
    [gl, camera, meshRef, raycaster, onFacePicked]
  );

  return pick;
}

// ─── Camera Auto-Fit ──────────────────────────────────────────────
function CameraFit() {
  const { camera, size, invalidate } = useThree();
  const bbox = useAppStore(s => s.meshData?.bbox);
  const viewResetTick = useAppStore(s => s.viewResetTick);
  const framing = useRef<{
    center: THREE.Vector3;
    rotation: THREE.Quaternion;
    projection: ReturnType<typeof projectedSize>;
    zoom: number;
  } | null>(null);

  // Changing the pose is reserved for new geometry and an explicit reset.
  // Paint, region edits and window resizing must preserve the orbit target.
  useLayoutEffect(() => {
    const vertices = useAppStore.getState().meshData?.vertices;
    framing.current = null;
    if (!bbox || !vertices?.length) return;
    const { min, max } = bbox;
    const center = new THREE.Vector3((min[0] + max[0]) / 2, (min[2] + max[2]) / 2, -(min[1] + max[1]) / 2);
    const span = Math.max(max[0] - min[0], max[1] - min[1], max[2] - min[2]);
    if (span < .001) return;
    const cam = camera as THREE.OrthographicCamera;
    cam.position.set(.4, .4, 1).setLength(span * 10).add(center);
    cam.lookAt(center);
    cam.near = span * 4;
    cam.far = span * 16;
    const rotation = cam.quaternion.clone();
    framing.current = { center, rotation, projection: projectedSize(vertices, center, rotation), zoom: cam.zoom };
    const syncTarget = () => {
      _orbitControls?.target.copy(center);
      _orbitControls?.update();
      invalidate();
    };
    if (_orbitControls) syncTarget();
    else {
      const frame = requestAnimationFrame(syncTarget);
      return () => cancelAnimationFrame(frame);
    }
  }, [camera, bbox, viewResetTick, invalidate]);

  useLayoutEffect(() => {
    const vertices = useAppStore.getState().meshData?.vertices;
    const fit = framing.current;
    const cam = camera as THREE.OrthographicCamera;
    // A different zoom means the user has taken over. Keep it until reset.
    if (!fit || !vertices || cam.zoom !== fit.zoom || !size.width || !size.height) return;
    if (fit.rotation.angleTo(cam.quaternion) > .0001) {
      fit.rotation.copy(cam.quaternion);
      fit.projection = projectedSize(vertices, fit.center, fit.rotation);
    }
    cam.zoom = fit.zoom = studioZoom(fit.projection, size.width, size.height);
    cam.updateProjectionMatrix();
    invalidate();
  }, [camera, bbox, viewResetTick, size.width, size.height, invalidate]);

  return null;
}

// ─── Controls Bridge ──────────────────────────────────────────────
// Camera control mapping. Matches the i18n help text (left=rotate, right=pan, middle=zoom).
// Assigned imperatively on the controls instance so React re-renders never re-apply
// a fresh mouseButtons object and wipe the Space-hold LEFT=PAN override used
// by the lasso/paint handlers.
function ControlsBridge() {
  const ref = useRef<any>(null);
  const activeTool = useAppStore((s) => s.activeTool);

  useEffect(() => {
    _orbitControls = ref.current;
    // Apply the (tool + over-model) button mapping now that the controls exist.
    applyCameraButtons();
    // Diagnostic: log camera state around right-drag (pan) operations to
    // distinguish true rotation from perspective-parallax apparent rotation.
    const el = ref.current?.domElement;
    if (el) {
      const onDown = (e: PointerEvent) => {
        if (e.button === 2 && _orbitControls) {
          const c = (_orbitControls as unknown as { object: THREE.Camera }).object;
          const t = _orbitControls.target;
          log.info("PanDiag", "RIGHT-down", {
            pos: [c.position.x.toFixed(2), c.position.y.toFixed(2), c.position.z.toFixed(2)],
            tgt: [t.x.toFixed(2), t.y.toFixed(2), t.z.toFixed(2)],
            quat: [c.quaternion.x.toFixed(4), c.quaternion.y.toFixed(4), c.quaternion.z.toFixed(4), c.quaternion.w.toFixed(4)],
          });
        }
      };
      const onUp = (e: PointerEvent) => {
        if (e.button === 2 && _orbitControls) {
          const c = (_orbitControls as unknown as { object: THREE.Camera }).object;
          const t = _orbitControls.target;
          log.info("PanDiag", "RIGHT-up", {
            pos: [c.position.x.toFixed(2), c.position.y.toFixed(2), c.position.z.toFixed(2)],
            tgt: [t.x.toFixed(2), t.y.toFixed(2), t.z.toFixed(2)],
            quat: [c.quaternion.x.toFixed(4), c.quaternion.y.toFixed(4), c.quaternion.z.toFixed(4), c.quaternion.w.toFixed(4)],
          });
        }
      };
      el.addEventListener("pointerdown", onDown);
      el.addEventListener("pointerup", onUp);
      return () => {
        el.removeEventListener("pointerdown", onDown);
        el.removeEventListener("pointerup", onUp);
      };
    }
    return () => { _orbitControls = null; };
  }, []);

  // Mouse-button mapping is owned by the single `applyCameraButtons()` helper
  // (module scope). It maps LEFT context-sensitively (paint on model vs rotate
  // on empty space) using the shared `overModelRef`. Called here on tool change
  // AND from the hover path in MeshDisplay, so there is exactly one writer and
  // the mapping never goes stale (iteration 15, req #1).
  useEffect(() => {
    applyCameraButtons();
  }, [activeTool]);

  return (
    <OrbitControls
      ref={ref}
      makeDefault
      enableRotate
      enablePan
      enableZoom
      // Orthographic camera: wheel/dolly adjusts `camera.zoom` instead of moving
      // the camera. Clamp it so the model can't be zoomed into the void.
      // 500× allows inspecting sub-millimeter features on mm-scale prints (iteration 22:
      // was 50, too restrictive for detailed work).
      minZoom={0.1}
      maxZoom={500}
      // REFUTE-driven fix (iteration 7, problem 1): drei defaults
      // enableDamping=true, which keeps applying camera inertia every frame.
      // After a left-drag rotate, that leftover angular velocity is still
      // integrated while the user right-drag PANS, reading as "extra rotation"
      // during pan. Disabling damping makes every drag stop exactly on release
      // — pan no longer carries a phantom orbit.
      enableDamping={false}
      screenSpacePanning
    />
  );
}

// ─── Adaptive Grid ────────────────────────────────────────────────
function AdaptiveGrid() {
  const light = useAppStore(s => s.theme === "light");
  const bbox = useAppStore(s => s.meshData?.bbox);
  const vertices = useAppStore(s => s.meshData?.vertices);
  const showGround = useAppStore(s => !s.studioMinimal && s.shadingMode !== "flat");
  const shadow = useAppStore(s => s.hiddenSegments.size === 0);
  const ground = useMemo(() => bbox && vertices && studioGround(bbox, vertices), [bbox, vertices]);
  const uniforms = useMemo(() => ground && ({
    size: { value: ground.size }, contact: { value: ground.contact },
    radius: { value: ground.radius }, footprint: { value: ground.footprint },
    shade: { value: shadow ? (light ? 1 : 1.85) : 0 },
    ink: { value: new THREE.Color(light ? 0x3e526b : 0xc2ced9) },
  }), [ground, shadow, light]);
  if (!showGround || !ground || !uniforms) return null;
  return (
    <mesh rotation={[-Math.PI / 2, 0, 0]} position={ground.center} renderOrder={-1}>
      <planeGeometry args={[ground.size, ground.size]} />
      <shaderMaterial transparent depthWrite={false} uniforms={uniforms}
        vertexShader={groundVertex} fragmentShader={groundFragment} />
    </mesh>
  );
}

// ─── Brush Cursor (hover radius preview) ──────────────────────────
interface HoverInfo {
  position: THREE.Vector3;
  normal: THREE.Vector3;
}

// ─── Segment Outline (boundary edges for selected segment) ────────
// `labels` is ordered: `labels[0]` is the anchor and keeps the established
// outline colour; any further labels (the rest of the merge multi-select,
// issue #16) share a secondary colour so anchor vs sources read at a glance.
// Single-label callers (selection highlight, hover) pass a one-element array.
type Outlines = ReturnType<typeof outlineClient>;

function useOutlines(client: Outlines, query: Query) {
  const [result, setResult] = useState<{ client: Outlines; query: Query; lines: Float32Array[] }>();
  useEffect(() => client.request(query, lines => setResult({ client, query, lines })), [client, query]);
  return useMemo(() => {
    if (result?.client !== client || result.query !== query) return [];
    return result.lines.map(vertices => {
      if (!vertices.length) return null;
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.BufferAttribute(vertices, 3));
      return geo;
    });
  }, [client, query, result]);
}

function SegmentOutline({ labels, edgeMap }: { labels: number[]; edgeMap: Outlines }) {
  const overlay = useOverlayColors();
  const hidden = useAppStore(s => s.hiddenSegments);
  const labelKey = labels.join(",");
  const query = useMemo(() => ({ labels, hidden: [...hidden] }), [labelKey, hidden]);
  const [anchor, secondary] = useOutlines(edgeMap, query);
  if (!anchor && !secondary) return null;

  return (
    <>
      {anchor && (
        <lineSegments geometry={anchor}>
          <lineBasicMaterial color={overlay.outline} transparent opacity={.9} depthWrite={false} />
        </lineSegments>
      )}
      {secondary && (
        <lineSegments geometry={secondary}>
          <lineBasicMaterial color={overlay.cursor} transparent opacity={.9} depthWrite={false} />
        </lineSegments>
      )}
    </>
  );
}

// ─── Colour-set outline (issue #23) ─────────────────────────────
/// Boundary outline for an arbitrary FACE SET — used when hovering a
/// used-colour swatch, where the colour may span many regions and the
/// per-label SegmentOutline cannot express it. Mirrors SegmentOutline's
/// boundary walk (an edge is on the boundary when any adjacent face is
/// outside the set, or the edge borders nothing), keyed by set membership
/// instead of a label.
function FaceSetOutline({ faces, edgeMap }: { faces: number[]; edgeMap: Outlines }) {
  const overlay = useOverlayColors();
  const hidden = useAppStore(s => s.hiddenSegments);
  const query = useMemo(() => ({ selected: new Uint32Array(faces), hidden: [...hidden] }), [faces, hidden]);
  const [geometry] = useOutlines(edgeMap, query);

  if (!geometry) return null;
  return (
    <lineSegments geometry={geometry}>
      <lineBasicMaterial color={overlay.outline} transparent opacity={.9} depthWrite={false} />
    </lineSegments>
  );
}

// ─── Nearest local vertex (snap preview, frontend-only) ────────
/// Snap a model-local point to the nearest mesh vertex using the loaded
/// vertex array. Equivalent to the backend `nearest_vertex` (Euclidean kd-tree
/// lookup) but computed locally for zero-latency hover preview. Returns the
/// vertex position in LOCAL coords (same space as `meshData.vertices`).
function nearestVertexLocal(vertices: ArrayLike<number>, p: THREE.Vector3): THREE.Vector3 | null {
  if (!vertices || vertices.length < 3) return null;
  let best = -1;
  let bestSq = Infinity;
  for (let i = 0; i < vertices.length; i += 3) {
    const dx = vertices[i] - p.x;
    const dy = vertices[i + 1] - p.y;
    const dz = vertices[i + 2] - p.z;
    const sq = dx * dx + dy * dy + dz * dz;
    if (sq < bestSq) {
      bestSq = sq;
      best = i / 3;
    }
  }
  if (best < 0) return null;
  return new THREE.Vector3(vertices[best * 3], vertices[best * 3 + 1], vertices[best * 3 + 2]);
}

// ─── Nearest same-side vertex (lasso snap, frontend preview) ─────
/// Mirrors the backend `snap_point_to_vertex_on_face` (iteration 12):
/// three-tier candidate restriction with local snap radius k×maxEdge(hit_face).
/// Tier 1: 1-ring same-side within threshold.  Tier 2: hit-face-only same-side.
/// Tier 3: hit-face-only any vertex.  Never falls back to global nearest.
/// The preview dot lands EXACTLY where the committed point lands (same formula).
const SNAP_K = 1.5; // shared with backend manual.rs — keep in sync

function nearestVertexLocalOnFace(
  vertices: ArrayLike<number>,
  faces: ArrayLike<number>,
  p: THREE.Vector3,
  faceIndex: number,
  faceNormal: THREE.Vector3,
  index: LassoIndex,
): { point: THREE.Vector3; vertexIndex: number } | null {
  const vertexNormals = index.normals;
  if (faceIndex < 0 || vertexNormals.length === 0) {
    const g = nearestVertexLocal(vertices, p);
    return g ? { point: g, vertexIndex: -1 } : null;
  }
  const fi3 = faceIndex * 3;
  const hv0 = faces[fi3], hv1 = faces[fi3 + 1], hv2 = faces[fi3 + 2];

  // Local snap radius: k × longest edge of hit face (auto-adapts to density).
  const e01sq = (vertices[hv0*3]-vertices[hv1*3])**2 + (vertices[hv0*3+1]-vertices[hv1*3+1])**2 + (vertices[hv0*3+2]-vertices[hv1*3+2])**2;
  const e12sq = (vertices[hv1*3]-vertices[hv2*3])**2 + (vertices[hv1*3+1]-vertices[hv2*3+1])**2 + (vertices[hv1*3+2]-vertices[hv2*3+2])**2;
  const e20sq = (vertices[hv2*3]-vertices[hv0*3])**2 + (vertices[hv2*3+1]-vertices[hv0*3+1])**2 + (vertices[hv2*3+2]-vertices[hv0*3+2])**2;
  const maxSnapSq = Math.max(e01sq, e12sq, e20sq) * SNAP_K * SNAP_K;

  // Candidate sets
  const faceOnly = [hv0, hv1, hv2];
  const oneRing = new Set<number>(faceOnly);
  for (const v of faceOnly) {
    for (const f of adjacentFaces(index, v)) {
      oneRing.add(faces[f * 3]);
      oneRing.add(faces[f * 3 + 1]);
      oneRing.add(faces[f * 3 + 2]);
    }
  }

  // Same-side normal threshold for lasso vertex snap (must match
  // backend manual.rs snap_point_to_vertex_on_face).  60° (was 50°) —
  // covers cube-corner case arccos(1/√3)≈54.74° with margin.
  const SNAP_COS_THRESH = Math.cos((60 * Math.PI) / 180);
  const fnx = faceNormal.x, fny = faceNormal.y, fnz = faceNormal.z;

  // Pick nearest same-side from a candidate list → (pos, sqDist, vertexIndex) or null
  const pickSameSide = (cands: Iterable<number>): [THREE.Vector3, number, number] | null => {
    let best: THREE.Vector3 | null = null; let bestSq = Infinity; let bestVi = -1;
    for (const vi of cands) {
      const nx = vertexNormals[vi*3], ny = vertexNormals[vi*3+1], nz = vertexNormals[vi*3+2];
      if (nx*fnx + ny*fny + nz*fnz < SNAP_COS_THRESH) continue;
      const dx = vertices[vi*3] - p.x, dy = vertices[vi*3+1] - p.y, dz = vertices[vi*3+2] - p.z;
      const sq = dx*dx + dy*dy + dz*dz;
      if (sq < bestSq) { bestSq = sq; bestVi = vi; best = new THREE.Vector3(vertices[vi*3], vertices[vi*3+1], vertices[vi*3+2]); }
    }
    return best ? [best, bestSq, bestVi] : null;
  };

  // Pick nearest ANY from candidates (no normal check) → (pos, vertexIndex)
  const pickAny = (cands: Iterable<number>): [THREE.Vector3, number] | null => {
    let best: THREE.Vector3 | null = null; let bestSq = Infinity; let bestVi = -1;
    for (const vi of cands) {
      const dx = vertices[vi*3] - p.x, dy = vertices[vi*3+1] - p.y, dz = vertices[vi*3+2] - p.z;
      const sq = dx*dx + dy*dy + dz*dz;
      if (sq < bestSq) { bestSq = sq; bestVi = vi; best = new THREE.Vector3(vertices[vi*3], vertices[vi*3+1], vertices[vi*3+2]); }
    }
    return best ? [best, bestVi] : null;
  };

  // ── Tier 1: 1-ring same-side within local threshold ───────────
  const t1 = pickSameSide(oneRing);
  if (t1 && t1[1] <= maxSnapSq) return { point: t1[0], vertexIndex: t1[2] };

  // ── Tier 2: hit-face-only same-side ──────────────────────────
  const t2 = pickSameSide(faceOnly);
  if (t2) return { point: t2[0], vertexIndex: t2[2] };

  // ── Tier 3: hit-face-only any vertex (degenerate fallback) ────
  const t3 = pickAny(faceOnly);
  if (t3) return { point: t3[0], vertexIndex: t3[1] };

  // Absolute last resort: global nearest (bad face data only).
  const g = nearestVertexLocal(vertices, p);
  return g ? { point: g, vertexIndex: -1 } : null;
}

/// Result of a raycast hit on the mesh surface in model-local coordinates.
interface LocalHit {
  /** Hit point in model-local coords (same space as meshData.vertices) */
  point: THREE.Vector3;
  /** Index of the intersected triangle (faceIndex * 3 = first index in geometry.index) */
  faceIndex: number;
  /** Geometric normal of the hit triangle, in model-local coords. */
  normal: THREE.Vector3;
}

// ─── Lasso Overlay (manual region selection) ────────────────────
function LassoOverlay({ points, preview, closing, dotSize, snap }: {
  points: THREE.Vector3[];
  preview: THREE.Vector3 | null;
  closing: boolean;
  dotSize: number;
  snap?: THREE.Vector3 | null;
}) {
  // Hook must run before the early return so the hook order stays stable.
  const overlay = useOverlayColors();
  if (points.length === 0 && !preview) return null;

  // Polyline segments: consecutive clicked points + rubber band to cursor.
  const segPos: number[] = [];
  for (let i = 0; i + 1 < points.length; i++) {
    const a = points[i], b = points[i + 1];
    segPos.push(a.x, a.y, a.z, b.x, b.y, b.z);
  }
  if (preview && points.length > 0) {
    const last = points[points.length - 1];
    segPos.push(last.x, last.y, last.z, preview.x, preview.y, preview.z);
  }

  // All markers use the same sphere shape for visual consistency.
  // Confirmed = solid blue spheres; start point = green (yellow when closing);
  // snap preview = semi-transparent cyan (clearly "not yet placed").
  const r = dotSize;

  return (
    <group>
      {segPos.length > 0 && (
        <lineSegments>
          <bufferGeometry>
            <bufferAttribute attach="attributes-position" args={[new Float32Array(segPos), 3]} />
          </bufferGeometry>
          <lineBasicMaterial
            color={closing ? overlay.outline : 0x4a9eff}
            linewidth={2}
            depthTest={false}
          />
        </lineSegments>
      )}
      {/* Confirmed selected points — uniform small spheres */}
      {points.map((p, idx) => (
        <mesh key={idx} position={p}>
          <sphereGeometry args={[r, 10, 10]} />
          <meshBasicMaterial
            color={idx === 0 ? (closing ? overlay.outline : overlay.lassoStart) : 0x4a9eff}
            depthTest={false}
          />
        </mesh>
      ))}
      {/* Snap preview — semi-transparent cyan, clearly "not yet confirmed" */}
      {snap && (
        <mesh position={snap}>
          <sphereGeometry args={[r * 1.1, 10, 10]} />
          <meshBasicMaterial color={overlay.cursor} transparent opacity={0.5} depthTest={false} />
        </mesh>
      )}
    </group>
  );
}

// ─── Main Mesh Display ────────────────────────────────────────────
function MeshDisplay() {
  const meshData = useAppStore((s) => s.meshData);
  const segmentView = useAppStore((s) => s.segmentView);
  const selectedSegment = useAppStore((s) => s.selectedSegment);
  // Issue #23: which colour's faces to outline (hovered used-colour swatch),
  // computed straight from the flat RGBA buffer — O(F) per hover change,
  // memoised so a 148k-face model costs a few ms.
  const usedColourHover = useAppStore((s) => s.usedColourHover);
  // Issue #29 governance (acceptance round 4): outline the whole live stroke
  // when its 绘制颜色 swatch is hovered — blended variants included.
  const paintSourceHoverFaces = useAppStore((s) => s.paintSourceHoverFaces);
  const usedColourFaces = useMemo(() => {
    if (!usedColourHover || !meshData) return null;
    const [r, g, b] = usedColourHover;
    const fc = meshData.faceColors;
    const out: number[] = [];
    for (let f = 0; f * 4 + 2 < fc.length; f++) {
      if (fc[f * 4] === r && fc[f * 4 + 1] === g && fc[f * 4 + 2] === b) out.push(f);
    }
    return out;
  }, [usedColourHover, meshData]);
  const hoveredSegment = useAppStore((s) => s.hoveredSegment);
  const setHoveredSegment = useAppStore((s) => s.setHoveredSegment);
  // Merge multi-select (issue #16): read for outline rendering, toggle handler
  // for the Ctrl+click pick branch.
  const mergePicked = useAppStore((s) => s.mergePicked);
  const activeTool = useAppStore((s) => s.activeTool);
  const brushRadius = useAppStore((s) => s.brushRadius);
  const gradientActive = useAppStore(s =>
    s.gradientEnabled && isGradientTool(s.activeTool) && !s.meshData?.texturePainting);
  const gradientStartColor = useAppStore(s => s.gradientStops[0]);
  const savedGradientGuide = useAppStore(s => s.showSavedGradientGuide ? s.gradientContext : null);
  const pendingPreview = useRef(new Map<GradientHit[], Extract<GradientPaintJob, { tool: PaintTool.Brush }>>());
  const gradientPreview = useRef<GradientGesture | null>(null);
  const shadingMode = useAppStore((s) => s.shadingMode);
  const currentColor = useAppStore((s) => s.currentColor);
  const [dragPreview, setDragPreview] = useState<{ label: number; color: string } | null>(null);
  const overlayColors = useOverlayColors();
  const inspectorHover = useAppStore(s => s.inspectorHover);
  const isFillPreview = activeTool === PaintTool.Fill && !gradientActive && inspectorHover === null && hoveredSegment !== null;
  const renderedHighlightLabelRef = useRef<number | null>(null);
  const setStatusMessage = useAppStore((s) => s.setStatusMessage);
  const setLastPaintDebug = useAppStore((s) => s.setLastPaintDebug);
  const setHoverProbe = useAppStore((s) => s.setHoverProbe);
  const addSeedPoint = useAppStore((s) => s.addSeedPoint);
  const seedPoints = useAppStore((s) => s.seedPoints);
  const clearSeedPoints = useAppStore((s) => s.clearSeedPoints);
  const seedEraseMode = useAppStore((s) => s.seedEraseMode);
  const removeSeedPoint = useAppStore((s) => s.removeSeedPoint);
  const setSeedEraseMode = useAppStore((s) => s.setSeedEraseMode);
  const seedPickMode = useAppStore((s) => s.seedPickMode);
  const setSeedPickMode = useAppStore((s) => s.setSeedPickMode);
  const suggestedSeeds = useAppStore((s) => s.suggestedSeeds);
  const acceptSuggestedSeed = useAppStore((s) => s.acceptSuggestedSeed);

  // GUI audit 2026-10-02 (B17): the fill/brush HUD diagnostics are per-model
  // observations — after loading a DIFFERENT mesh they described faces that no
  // longer exist. Face count is the cheapest swap signal: partitioning never
  // changes it (labels do), only a (re)load does. The first observation is
  // exempt so a fresh page doesn't clear a just-arrived model's diagnostics.
  const faceCount = meshData?.faceCount ?? null;
  const prevFaceCountRef = useRef<number | null>(null);
  useEffect(() => {
    if (prevFaceCountRef.current !== null && faceCount !== prevFaceCountRef.current) {
      setLastPaintDebug(null);
      setHoverProbe(null);
    }
    prevFaceCountRef.current = faceCount;
  }, [faceCount, setLastPaintDebug, setHoverProbe]);

const planarRegions = useAppStore((s) => s.planarRegions);
const planarRegionsVisible = useAppStore((s) => s.planarRegionsVisible);
const multiviewRegions = useAppStore((s) => s.multiviewRegions);
const multiviewRegionsVisible = useAppStore((s) => s.multiviewRegionsVisible);
const crossSectionRegions = useAppStore((s) => s.crossSectionRegions);
const crossSectionRegionsVisible = useAppStore((s) => s.crossSectionRegionsVisible);
const eyeRegions = useAppStore((s) => s.eyeRegions);
const eyeRegionsVisible = useAppStore((s) => s.eyeRegionsVisible);
  const invalidate = useThree(s => s.invalidate);
  const { buildGeometry, publishGeometry, applyPackedColors, updateFaceColors } = useMesh(invalidate);
  // Imperative material, geometry and cursor edits need a frame on demand.
  useLayoutEffect(() => { invalidate(); });

  const { paintFace } = usePaintTool();
  const { paintSegmentFace, finalizeSegment, manualRegionAddPoint, finalizeManualRegion, undo, redo, historyState, syncHiddenLabels } = useTauriCommand();
  const { undo: historyUndo, redo: historyRedo } = useUndoRedo({ undo, redo, historyState });
  const t = useT();
  const meshRef = useRef<THREE.Mesh>(null);
  // Seed smear-erase: true between pointerdown and pointerup while 启用种子擦除.
  const eraseDragRef = useRef(false);
  // (0.2.0 transformMode selector intentionally not ported — no transform feature on 012)
  // Issue #24: write the per-face hidden flags straight into the aHidden
  // vertex attribute — the SAME proven pipeline the segment-label attribute
  // uses (an earlier data-texture attempt silently failed to discard on
  // GPU). O(F) per toggle ≈ a few ms at 1.5M faces; imperceptible for a
  // click. meshRef.current.geometry is rebuilt by useMesh on import/view
  // change, and this re-fires with it (meshData dep).
  const viewSelectedRegions = useAppStore((s) => s.viewSelectedRegions);
  const hiddenSegments = useAppStore((s) => s.hiddenSegments);
  const modelFaceLabels = useAppStore((s) => s.meshData?.segmentLabels);
  useEffect(() => {
    const geo = meshRef.current?.geometry;
    if (!geo || !modelFaceLabels) return;
    const faceCount = modelFaceLabels.length;
    let attr = geo.getAttribute("aHidden") as THREE.BufferAttribute | undefined;
    const last = geo.userData.visibility;
    if (last?.labels === modelFaceLabels && last.hiddenSegments === hiddenSegments &&
        last.selected === viewSelectedRegions && last.merge === mergePicked) return;
    geo.userData.visibility = { labels: modelFaceLabels, hiddenSegments, selected: viewSelectedRegions, merge: mergePicked };
    if (!attr || attr.count < faceCount * 3) {
      attr = new THREE.BufferAttribute(new Int8Array(faceCount * 3), 1);
      geo.setAttribute("aHidden", attr);
    }
    const arr = attr.array;
    const selected = new Set([...viewSelectedRegions, ...mergePicked]);
    if (hiddenSegments.size === 0 && selected.size === 0) {
      arr.fill(0);
    } else {
      for (let f = 0; f < faceCount; f++) {
        // Reuse the visibility channel for closed selected shells with no
        // open boundary. Hidden takes precedence over the selection rim.
        const label = modelFaceLabels[f];
        const v = hiddenSegments.has(label) ? 1 : selected.has(label) ? -1 : 0;
        arr[f * 3] = v;
        arr[f * 3 + 1] = v;
        arr[f * 3 + 2] = v;
      }
    }
    uploadAll(attr);
    invalidate();
  }, [invalidate, hiddenSegments, modelFaceLabels, meshRef, viewSelectedRegions, mergePicked]);

  const isPainting = useRef(false);
  // Segment paint state: track current label + painted faces for dedup
  const segmentStroke = useRef<SegmentStroke | null>(null);
  const paintPointer = useRef<number | null>(null);
  const { gl, camera } = useThree();
  const raycaster = useMemo(() => {
    const r = new THREE.Raycaster();
    // BVH: return only the nearest hit (we only ever read hits[0]).
    r.firstHitOnly = true;
    return r;
  }, []);
  const hoverInfoRef = useRef<HoverInfo | null>(null);

  // Tools that show brush cursor
  const isBrushTool = activeTool === "brush" || activeTool === "spray" ||
    activeTool === "smart" || activeTool === "eraser";
  const isSegmentTool = activeTool === "segment";
  // Tools whose action is bounded by `brushRadius` and therefore need the radius
  // ring preview + Ctrl+wheel resize.
  // NOTE: Fill tool intentionally excluded — fill is a click-to-flood operation
  // (whole partition or connected region); its visual feedback is the shader
  // whole-segment highlight (option B), not a radius ring (iteration 21).
  const isRadiusTool = isBrushTool;
  const refreshOverlay = useBrushOverlay({
    mesh: meshRef, cursor: hoverInfoRef, preview: gradientPreview, pending: pendingPreview,
    enabled: isRadiusTool,
    gradient: gradientActive, radius: brushRadius, color: gradientActive ? gradientStartColor : currentColor,
  });

  // Lasso (manual region) state
  const isLassoTool = activeTool === "lasso";
  const isSeedTool = activeTool === "seed";
  // Seed sub-mode drives the cursor: seeds only sow in manual (grow) mode.
  const segmentMode = useAppStore((s) => s.segmentMode);
  // View/Navigate mode: left button rotates the camera (no tool action).
  const isViewTool = activeTool === "view";
  // Tools that TARGET a partition and therefore show the whole-segment highlight
  // (option B shader) on hover — fill (shows what will be flooded), picker
  // (eyedropper region), segment (manual partition under cursor). Everything
  // else (view / brush / spray / smart / eraser / lasso) does NOT need the
  // partition hover: gating it off means no segmentLabels lookup, no
  // setHoveredSegment store churn, and the shader uniform stays at -1 (a no-op)
  // on every frame — this is what removed the all-tools stutter the user hit.
  //
  // Iteration 78: seed tool joins the highlight club so the user can SEE which
  // partition the next click will pick / place into. The hover label itself
  // doubles as the live preview for the new Pick-for-Eye sub-mode: whatever
  // glows under the cursor is what a click would commit. Performance is
  // unaffected because the gate key was already non-trivial in segmentView.
  const isHighlightTool =
    activeTool === "fill" || activeTool === "picker" || activeTool === "segment" ||
    activeTool === "seed";
  const closeThreshold = useMemo(() => {
    const b = meshData?.bbox;
    if (!b) return 1.0;
    const dx = b.max[0] - b.min[0], dy = b.max[1] - b.min[1], dz = b.max[2] - b.min[2];
    // Tightened 0.012 → 0.004 (iteration 43): the old radius was ~1.2% of the
    // bbox diagonal, which is larger than a thin cable's diameter. Tracing a
    // cable (or any thin feature) could bring a new point within the radius of
    // the start in SPACE while it is topologically far along the feature —
    // the "ready to close" line lit up and the click was swallowed as a close
    // instead of adding the 3rd point. 0.4% of the diagonal is small enough
    // that only a genuine return to the start triggers it; the vertex-identity
    // check is unnecessary when closing from the same snapped points.
    return Math.max(0.01, Math.sqrt(dx * dx + dy * dy + dz * dz) * 0.004);
  }, [meshData?.bbox]);
  const dotSize = useMemo(() => {
    const b = meshData?.bbox;
    if (!b) return 1.0;
    const dx = b.max[0] - b.min[0], dy = b.max[1] - b.min[1], dz = b.max[2] - b.min[2];
    return Math.max(0.03, Math.sqrt(dx * dx + dy * dy + dz * dz) * 0.0008);
  }, [meshData?.bbox]);

  // Marker size for ALL seed markers (manual + suggested), iteration 63.
  // One unified size for both glyphs so they read as the same "sapling" family.
  // Deliberately smaller than the old ghost size (diag*0.006 → *0.0012): the
  // previous magenta-sphere + white-cross combo was ~20x the manual seed and
  // read as "too thick". Based on the bbox diagonal, same provenance as dotSize.
  const seedMarkerSize = useMemo(() => {
    const b = meshData?.bbox;
    if (!b) return 0.02;
    const dx = b.max[0] - b.min[0], dy = b.max[1] - b.min[1], dz = b.max[2] - b.min[2];
    // Acceptance round 5 #4: was 0.0012 (×diagonal) — markers were too small
    // to spot on a 1.5M-face model; +33%.
    return Math.max(0.0054, Math.sqrt(dx * dx + dy * dy + dz * dz) * 0.0016);
  }, [meshData?.bbox]);

  // Screen-space seed erase matching (acceptance round 9 — the actual fix).
  //
  // Seeds are stored MODEL-LOCAL (face centroids taken from
  // `meshData.vertices`, STL Z-up — see `src/types/mesh.ts`). The model and
  // its markers live inside the group rotated -π/2 about X (render tree
  // below), so local ≠ world: world = (x, z, -y). R6/R7 projected the LOCAL
  // point with the camera's world matrix; R8-first measured the world picking
  // ray against LOCAL seeds. Both errors are √2·ρ_yz — up to a whole model —
  // which is why no threshold ever helped. The fix is to convert local →
  // world FIRST, then compare in the pixels the user actually aims at.
  //
  // Matching the projected GLYPH (not the surface hit point) also makes the
  // target independent of surface angle, of whether the ray hits the mesh
  // under the marker, and of zoom (the radius is clamped in px). The pure
  // math lives in utils/seedErase.ts (unit-tested); this callback only owns
  // the local→world→NDC conversion and the store side effects.
  const eraseNearPointer = useCallback(
    (clientX: number, clientY: number): number => {
      if (seedPoints.length === 0) return -1;
      const rect = gl.domElement.getBoundingClientRect();
      const pointer = pointerToCanvasPx(clientX, clientY, rect);
      const ortho = camera as THREE.OrthographicCamera;
      // R3F sizes the ortho frustum to the canvas in CSS px, so camera.zoom
      // is exactly px-per-world-unit.
      const radiusPx = seedEraseRadiusPx(seedMarkerSize, ortho.zoom || 1);
      const mesh = meshRef.current;
      // No mesh → no markers to erase. Never fall back to projecting the local
      // coordinates as if they were world — that is precisely this bug.
      if (!mesh) return -1;
      const v = new THREE.Vector3();
      const projectSeed = (s: SeedLike) => {
        v.set(s.x, s.y, s.z);
        // LOCAL → WORLD. Skipping this line is the entire bug (see above).
        mesh.localToWorld(v);
        v.project(camera);
        return {
          x: (v.x * 0.5 + 0.5) * rect.width,
          y: (-v.y * 0.5 + 0.5) * rect.height,
        };
      };
      const hit = nearestSeedPx(seedPoints, projectSeed, pointer, radiusPx);
      if (!hit) {
        // Nearest seed even when outside the radius — one number that says
        // whether the aim or the projection is off.
        const near = nearestSeedPx(seedPoints, projectSeed, pointer, Infinity);
        log.info("Viewport", "[seed-erase] miss", {
          seeds: seedPoints.length,
          nearestPx: near ? Math.round(near.distancePx) : null,
          radiusPx: Math.round(radiusPx),
        });
        setStatusMessage(t("seed.eraseMiss"));
        return -1;
      }
      log.info("Viewport", "[seed-erase] hit", {
        seed: hit.index,
        distPx: Math.round(hit.distancePx),
        radiusPx: Math.round(radiusPx),
      });
      removeSeedPoint(hit.index);
      setStatusMessage(t("seed.erased", seedPoints.length - 1));
      return hit.index;
    },
    [seedPoints, removeSeedPoint, setStatusMessage, t, seedMarkerSize, gl, camera, meshRef]
  );


  // Seed-shaped cursor for the plain sowing state (see the cursor effect
  // below). SVG data URI: amber seed body with a green sprout, hotspot (10,17)
  // = the seed tip that actually lands the click. "#" must stay %23-escaped.
  const SEED_CURSOR =
    `url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='20' height='20' viewBox='0 0 20 20'%3E%3Cpath d='M10 17C6.2 13.2 5 9.8 5 7.6 5 4.6 7.2 3 10 3s5 1.6 5 4.6c0 2.2-1.2 5.6-5 9.4z' fill='%23eab308' stroke='%2342200a' stroke-width='1.2'/%3E%3Cpath d='M10 6.6c-.2-2 1.2-3.6 3.4-3.6.2 2-1.2 3.6-3.4 3.6z' fill='%234ade80' stroke='%23166534' stroke-width='.8'/%3E%3C/svg%3E") 10 17, crosshair`;

  // Eraser cursor for 启用种子擦除: a pink eraser block, hotspot at the
  // erasing edge (user feedback: the sowing seed cursor must not read as
  // "still placing seeds" once erasing is armed).
  const ERASER_CURSOR =
    `url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='20' height='20' viewBox='0 0 20 20'%3E%3Cg transform='rotate(-40 10 10)'%3E%3Crect x='4' y='7' width='12' height='7' rx='1.5' fill='%23fca5a5' stroke='%237f1d1d' stroke-width='1.1'/%3E%3Crect x='4' y='12' width='12' height='3.5' rx='1.2' fill='%23fef2f2' stroke='%237f1d1d' stroke-width='1.1'/%3E%3C/g%3E%3C/svg%3E") 4 18, default`;

  // Set canvas cursor based on active tool
  useEffect(() => {
    const canvas = gl.domElement;
    // Iteration 78: Pick-for-Eye sub-mode wins over the seed tool's default
    // cursor so the user can tell at a glance that the next mesh click will
    // SELECT a partition rather than place a seed. Cursor update needs both
    // sub-mode flags; the tool class alone is ambiguous.
    if (isSeedTool && seedPickMode) {
      canvas.style.cursor = "pointer";
    } else if (isSeedTool && seedEraseMode) {
      // 启用种子擦除 gets its own eraser-shaped cursor (user feedback: the
      // seed cursor wrongly persisted into erase mode, advertising "still
      // sowing" while the user is erasing).
      canvas.style.cursor = ERASER_CURSOR;
    } else if (isSeedTool && segmentMode === "manual") {
      // Sowing cursor ONLY in manual (grow) mode: in auto (fuse) mode a mesh
      // click never places a seed, so advertising one with the cursor was a
      // lie (user feedback: the cursor must follow the sub-mode or vanish).
      canvas.style.cursor = SEED_CURSOR;
    } else if (isBrushTool) {
      canvas.style.cursor = "crosshair";
    } else if (isSegmentTool) {
      canvas.style.cursor = SEGMENT_BRUSH_CURSOR;
    } else if (isLassoTool) {
      canvas.style.cursor = "crosshair";
    } else if (activeTool === "fill" || activeTool === "picker") {
      canvas.style.cursor = "pointer";
    } else {
      canvas.style.cursor = "default";
    }
    return () => { canvas.style.cursor = "default"; };
  }, [gl, isBrushTool, isSegmentTool, isLassoTool, isSeedTool, segmentMode, segmentView, seedPickMode, seedEraseMode, activeTool]);

  const geometry = useMemo(() => {
    log.info("MeshDisplay", "Building geometry", { segmentView });
    const geo = buildGeometry();
    if (geo) {
      const idx = geo.index;
      log.info("MeshDisplay", "Geometry ready", {
        faces: idx ? idx.count / 3 : 0,
        verts: geo.getAttribute("position")?.count ?? 0,
      });
    }
    return geo;
  }, [buildGeometry]);

  const surfacePreview = useAppStore(s => s.renderQuality !== "economy");
  useBrushShells(geometry, optimizedViewport && gradientActive && isRadiusTool && surfacePreview, refreshOverlay);

  // P1-8: publish the geometry ref AFTER commit. `buildGeometry` runs inside
  // the memo above, so publishing from within it would be a render-phase side
  // effect that StrictMode double-invokes and a discarded concurrent render
  // could leave behind.
  useLayoutEffect(() => {
    publishGeometry(geometry);
  }, [geometry, publishGeometry]);


  useEffect(() => {
    if (!geometry || !meshData || meshData.faceCount === 0) return;
    geometry.userData.pickSnapshot = true;
    const indexed = new THREE.BufferGeometry();
    indexed.setAttribute("position", new THREE.BufferAttribute(
      meshData.vertices instanceof Float32Array ? meshData.vertices : new Float32Array(meshData.vertices), 3));
    indexed.setIndex(new THREE.BufferAttribute(
      meshData.faces instanceof Uint32Array ? meshData.faces : new Uint32Array(meshData.faces), 1));
    let worker: Worker | undefined;
    let fallback: ReturnType<typeof setTimeout> | undefined;
    const buildLocally = () => {
      fallback = setTimeout(() => {
        try {
          geometry.boundsTree = new MeshBVH(indexed, { indirect: true } as never);
          releaseBlocks(geometry);
          refreshOverlay();
        } catch (error) {
          log.warn("MeshDisplay", "computeBoundsTree failed", { error: String(error) });
        }
      }, 0);
    };
    try {
      worker = new Worker(new URL("./meshBvh.worker.ts", import.meta.url), { type: "module" });
      // Keep the live buffers on the main thread and transfer independent copies.
      const positions = new Float32Array(meshData.vertices);
      const indices = new Uint32Array(meshData.faces);
      worker.onmessage = (event: MessageEvent<{ bounds?: SerializedBVH; error?: string }>) => {
        worker?.terminate();
        if (!event.data.bounds) {
          buildLocally();
          return;
        }
        geometry.boundsTree = MeshBVH.deserialize(event.data.bounds, indexed, { setIndex: false });
        releaseBlocks(geometry);
        refreshOverlay();
        log.info("MeshDisplay", "BVH ready", { faces: meshData.faceCount });
      };
      worker.onerror = () => { worker?.terminate(); buildLocally(); };
      worker.postMessage({ positions, indices }, [positions.buffer, indices.buffer]);
    } catch {
      worker?.terminate();
      buildLocally();
    }
    return () => {
      worker?.terminate();
      clearTimeout(fallback);
      geometry.disposeBoundsTree?.();
    };
  // Reactivate only when the geometry changes. Labels and colours are irrelevant to picking.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [geometry]);

  const edgeMap = useMemo(() => meshData ? outlineClient(meshData) : null,
    [meshData?.faces, meshData?.vertices, meshData?.segmentLabels, meshData?.segments]);
  useEffect(() => () => edgeMap?.dispose(), [edgeMap]);
  const [snapCache, setSnapCache] = useState<{ faces: ArrayLike<number>; index: LassoIndex } | null>(null);
  const vertexData = snapCache?.faces === meshData?.faces ? snapCache?.index : null;
  useEffect(() => {
    if (!meshData || !isLassoTool) {
      setSnapCache(null);
      return;
    }
    const { faces, vertices } = meshData;
    let active = true;
    let worker: Worker | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const fallback = () => {
      worker?.terminate();
      if (active) timer = setTimeout(() => setSnapCache({ faces, index: buildLassoIndex(vertices, faces) }), 0);
    };
    try {
      worker = new Worker(new URL("./lassoIndex.worker.ts", import.meta.url), { type: "module" });
      worker.onmessage = (event: MessageEvent<LassoIndex>) => {
        worker?.terminate();
        if (active) setSnapCache({ faces, index: event.data });
      };
      worker.onerror = fallback;
      const v = new Float32Array(vertices), f = new Uint32Array(faces);
      worker.postMessage({ vertices: v, faces: f }, [v.buffer, f.buffer]);
    } catch { fallback(); }
    return () => {
      active = false;
      worker?.terminate();
      clearTimeout(timer);
    };
  }, [meshData?.faces, meshData?.vertices, isLassoTool]);

  // Set of valid segment ids (membership test). Used to decide whether the face
  // under the cursor / clicked for Fill belongs to a real partition. CRITICAL:
  // auto_segment compresses labels to 0..K, so label 0 is a REAL segment — the
  // correct test is membership here, never `segmentLabels[faceId] != 0`.
  const segmentIds = useMemo(
    () => new Set((meshData?.segments ?? []).map((s) => s.id)),
    [meshData?.segments]
  );

  // id → faceCount map. Used by the hover gate (iteration 35) to tell a REAL
  // region (any meaningful face count) apart from a tiny auto "crumb" left over
  // after a large manual draw. Only crumbs may fail to steal focus from a manual
  // hover; real regions always take over so moving onto another partition
  // re-highlights it instead of freezing on the manual segment.
  const segmentFaceCount = useMemo(
    () => new Map((meshData?.segments ?? []).map((s) => [s.id, s.faceCount ?? 0])),
    [meshData?.segments]
  );

  // A segment is a "crumb" (too small to deserve hover focus) when it holds fewer
  // than this fraction of the model's total faces. Tiny leftovers of the old
  // seg=0 after drawing a big manual region must not hijack the highlight.
  const crumbFaceMax = Math.max(16, (meshData?.faceCount ?? 0) * 0.001);

  // ── Gate 0a: single source of truth for "what is highlighted on screen" ──
  //
  // With option B the highlight is a shader uniform (`uHighlightLabel`), so any
  // partition — including a whole-model "giant" — highlights in O(1) with no
  // geometry rebuild. The old `giantSegmentIds` performance guard is gone: we no
  // longer need to suppress hover on large partitions, so the highlight now
  // always agrees with what Fill will actually flood (the user's reported
  // contradiction — hover showed a single triangle yet Fill covered the whole
  // model — is resolved because both now describe the same whole segment).
  // Every consumer — the shader uniform and the HUD alike — reads this one
  // value, keeping that class of divergence unrepresentable.


  const renderedHighlightLabel = useMemo<number | null>(() => {
    if (dragPreview) return dragPreview.label;
    if (isFillPreview) return hoveredSegment;
    if (inspectorHover !== null && segmentIds.has(inspectorHover) && !hiddenSegments.has(inspectorHover)) return inspectorHover;
    // Issue #24 (feedback): realtime hover preview in the View/nav tool —
    // same contract as fill ("what a click would commit glows"): here a
    // click = Ctrl+click select.
    if (isViewTool) return hoveredSegment;

    if (segmentView) return selectedSegment;
    // Only partition-targeting tools show the hover highlight (option B). For
    // brush/view/etc. we never highlight — this is the single source of truth
    // the shader reads, so gating here also prevents a stale hoveredSegment
    // (left over from a previously-active highlight tool) from lingering on
    // screen. Matches the pointermove gate above.
    if (!isHighlightTool) return null;
    if (hoveredSegment === null) return null;
    return hoveredSegment;
  }, [dragPreview, isFillPreview, inspectorHover, segmentIds, hiddenSegments, isViewTool, segmentView, selectedSegment, hoveredSegment, isHighlightTool]);

  // Published after commit, never during render (P1-8). `enqueuePaint` reads it
  // synchronously from a pointer handler, so a layout effect is early enough.
  // Fill and drag previews are shader-only. A passing cursor should never
  // trigger a whole-model adjacency build or redraw a triangulated region.
  const previewingColor = isFillPreview || !!dragPreview;
  useLayoutEffect(() => {
    renderedHighlightLabelRef.current = renderedHighlightLabel;
  }, [renderedHighlightLabel]);

  // When the active tool is NOT a highlight tool, any hoveredSegment left over
  // from a previous highlight tool is meaningless — clear it so the store stays
  // clean and fill re-entry starts from a known state. The shader gate above
  // already prevents drawing it; this just resets the source value. Runs when
  // the tool class changes (and once on mount, harmlessly).
  useEffect(() => {
    if (!isHighlightTool && hoveredSegment !== null) setHoveredSegment(null);
  }, [isHighlightTool, hoveredSegment, setHoveredSegment]);

  // Iteration 35: if the highlighted segment disappears from the current mesh
  // (e.g. a background re-segment replaced its label, or undo/redo swapped the
  // segment set), drop the stale highlight IMMEDIATELY instead of letting it
  // linger on a label that no longer exists for many seconds. Previously the
  // untouched hoveredSegment stayed frozen until some unrelated event rewrote it.
  useEffect(() => {
    if (isHighlightTool && hoveredSegment !== null && !segmentIds.has(hoveredSegment)) {
      setHoveredSegment(null);
    }
  }, [segmentIds, isHighlightTool, hoveredSegment, setHoveredSegment]);

  const { assignHighlightMaterial, confirm } = useSurfaceEffects({
    label: renderedHighlightLabel, segmentView, selectedSegment,
    color: dragPreview?.color ?? (isFillPreview ? currentColor : overlayColors.cursor),
    opacity: dragPreview || isFillPreview ? .68 : .22,
  });
  const previousHidden = useRef(hiddenSegments);
  useEffect(() => {
    const previous = previousHidden.current;
    previousHidden.current = hiddenSegments;
    // Picking reflects visibility immediately. A brief tint identifies a
    // restored region without leaving a fading, unpickable shell behind.
    if (previous.size === hiddenSegments.size + 1) {
      const restored = [...previous].find(label => !hiddenSegments.has(label));
      if (restored != null) confirm(restored);
    }
  }, [hiddenSegments, confirm]);

  // Apply a HistoryResult from the backend. The frontend owns no timeline — it
  // only renders the patch the backend computed:
  //   - full === false → incremental colour patch via useMesh.updateFaceColors
  //     (writes the store buffer in place + uploads the touched GPU range).
  //   - full === true  → replace the whole mesh-data object so the memoised
  //     colour buffers + geometry rebuild and repaint (labels may have moved,
  //     which the segment view memoises on object identity).
  // Registered on a bridge so the Toolbar (which can't see this mesh instance)
  // can drive undo/redo through the one real `updateFaceColors`.
  const applyHistory = useCallback(
    (result: HistoryResult | null) => {
      if (!result || !isCurrentTabResult(result)) return;
      const st = useAppStore.getState();
      st.setHistoryFlags(result.canUndo, result.canRedo);
      if (!result.applied) return;
      st.setHoveredSegment(null);
      confirm(null);
      st.syncProjectionOwnership(result.hasProjectionPaint);
      st.restoreHistoryGradient(result.gradientContext, result.hasGradientPaint);
      if (result.full) {
        if (result.segmentLabels && result.segments && result.faceColors) {
          st.updateSegmentLabels(result.segmentLabels, result.segments, result.faceColors);
        }
      } else {
        applyPackedColors(result.faces, result.colors);
        const label = st.meshData?.segmentLabels[result.faces[0]];
        if (label != null && result.faces.length === segmentFaceCount.get(label) &&
            result.faces.every(f => st.meshData?.segmentLabels[f] === label)) confirm(label);
      }
    },
    [applyPackedColors, confirm, segmentFaceCount]
  );

  useEffect(() => {
    setHistoryApplier(applyHistory);
    return () => setHistoryApplier(null);
  }, [applyHistory]);

  // Raycast to surface, convert world hit → model-local coords.
  // Group is rotated -PI/2 about X, so worldToLocal yields local = (x, -z, y).
  const getLocalHit = useCallback(
    (clientX: number, clientY: number): LocalHit | null => {
      if (!meshRef.current || !geometry) return null;
      const rect = gl.domElement.getBoundingClientRect();
      const mouse = new THREE.Vector2(
        ((clientX - rect.left) / rect.width) * 2 - 1,
        -((clientY - rect.top) / rect.height) * 2 + 1
      );
      raycaster.setFromCamera(mouse, camera);
      const hits = visibleRaycast(raycaster, meshRef.current);
      if (hits.length === 0) return null;
      const h = hits[0];
      // Triangle normal (model-local), used for same-side snapping so lasso
      // points stay on the visible surface instead of leaking to a back face
      // through a thin shell (iteration 7, problem 2).
      let normal = new THREE.Vector3(0, 0, 1);
      const geo = meshRef.current.geometry;
      const idx = geo.index;
      if (h.faceIndex != null) {
        const posAttr = geo.getAttribute("position");
        // Non-indexed geometry (iteration 14): face f's vertices are at
        // 3f, 3f+1, 3f+2. Indexed geometry would need the index indirection.
        const ia = idx ? idx.getX(h.faceIndex * 3) : h.faceIndex * 3;
        const ib = idx ? idx.getX(h.faceIndex * 3 + 1) : h.faceIndex * 3 + 1;
        const ic = idx ? idx.getX(h.faceIndex * 3 + 2) : h.faceIndex * 3 + 2;
        const vA = new THREE.Vector3().fromBufferAttribute(posAttr, ia);
        const vB = new THREE.Vector3().fromBufferAttribute(posAttr, ib);
        const vC = new THREE.Vector3().fromBufferAttribute(posAttr, ic);
        normal = new THREE.Vector3()
          .crossVectors(vB.clone().sub(vA), vC.clone().sub(vA))
          .normalize();
      }
      return {
        point: meshRef.current.worldToLocal(h.point.clone()),
        faceIndex: h.faceIndex ?? -1,
        normal,
      };
    },
    [gl, camera, raycaster, meshRef, geometry]
  );

  const {
    draft: lassoDraft, lassoPoints, lassoPreview, lassoClosing, lassoSnap, lassoSnapRef,
    setLassoPreview, setLassoClosing, setLassoSnap, hasLassoDraft,
    popLassoPoint, clearLasso, prepareLassoClose, prepareLassoClick,
  } = useLassoDraft(isLassoTool, closeThreshold, { manualRegionAddPoint, finalizeManualRegion });

  const handleFacePicked = useCallback(
    async (
      faceId: number,
      opts?: Partial<PaintJob> & { origin?: THREE.Vector3; stroke?: SegmentStroke | null }
    ) => {
      if (isSegmentTool) {
        const stroke = opts?.stroke;
        if (!stroke || stroke.painted.has(faceId)) return;
        const result = await paintSegmentFace(faceId, stroke.label, opts?.strokeId ?? undefined);
        if (result && isCurrentTabResult(result)) {
          stroke.label = result.segmentLabel;
          stroke.painted.add(faceId);
          const labels = useAppStore.getState().meshData?.segmentLabels;
          if (labels) labels[faceId] = result.segmentLabel;
          const attr = meshRef.current?.geometry.getAttribute("aSegLabel") as THREE.BufferAttribute | undefined;
          if (attr) {
            attr.array.fill(result.segmentLabel, faceId * 3, faceId * 3 + 3);
            uploadFaces(attr, [faceId], 3);
          }
          const visibility = meshRef.current?.geometry.getAttribute("aHidden") as THREE.BufferAttribute | undefined;
          if (visibility && visibility.getX(faceId * 3) !== 0) {
            visibility.array.fill(0, faceId * 3, faceId * 3 + 3);
            uploadFaces(visibility, [faceId], 3);
          }
          updateFaceColors([faceId], [result.color]);
          setLastPaintDebug(
            t("segBrush.commit", faceId, result.segmentLabel)
          );
          useAppStore.getState().markHistoryDirty();
        }
      } else {
        const result = await paintFace(faceId, opts); // opts already has snapshotted hoveredSegment from enqueuePaint
        // iter30 PROBE: confirm what hoveredSegment actually arrived here (post-async).
        setHoverProbe(`[FILL-RX] opts.hover=${opts?.hoveredSegment ?? "null"} → passed to paintFace`);
        if (result && isCurrentTabResult(result)) {
          const gpu = updateFaceColors(result.updatedFaces, result.updatedColors);
          if (result.fillRouting === "segment" && result.updatedFaces.length) {
            confirm(result.fillTarget, opts?.origin, meshRef.current?.geometry.boundingSphere?.radius);
          }
          useAppStore.getState().syncProjectionOwnership(result.hasProjectionPaint);
          const first5 = result.updatedFaces.slice(0, 5).join(",");
          const state = useAppStore.getState();
          // Diagnostic: compare highlight face count vs actual fill face count.
          // Show both clicked-face label and hovered-segment target (iter 29 fix:
          // fill now prefers hoveredSegment over clicked-face label at boundaries).
          //
          // iter30 v7 (REFUTE B4): disambiguate hover=null vs hover=0 — six rounds
          // of fixes assumed (i) "hover was cleared to null" but never ruled out
          // (ii) "hover was legitimately set to 0 by a seg-0 crumb overwrite".
          // The `hover=` field now shows UNDEF/0/actual-id to distinguish these.
          const md = state.meshData;
          const clickedLbl = md?.segmentLabels?.[faceId];
          const hoverLbl = opts?.hoveredSegment; // snapshotted at enqueue time (click), not closure

          // Gate 0a. `renderedHover` is the label the SCREEN was highlighting at
          // click time, snapshotted from the same memo the highlight JSX reads —
          // so `highlighted` below is now literally the face set the user saw
          // lit up, not a third quantity derived from the fill target. The
          // routing comes back from paintFace rather than being recomputed here;
          // re-deriving it would reintroduce exactly the divergence this fixes.
          const renderedLbl = opts?.renderedHover === undefined ? null : opts.renderedHover;
          const highlightFaces =
            renderedLbl !== null ? segmentFaceCount.get(renderedLbl) ?? 0 : 0;
          const match =
            result.fillRouting !== "segment"
              ? `(route=${result.fillRouting}, equality not expected)`
              : highlightFaces === result.updatedFaces.length
                ? "✓"
                : "MISMATCH";
          const src = (hoverLbl != null && hoverLbl !== clickedLbl) ? "hover" : "click";
          const hoverDisplay = hoverLbl === undefined ? "UNDEF" : String(hoverLbl);
          setLastPaintDebug(
            `${activeTool} face=${faceId} hover=${hoverDisplay}(${src}) click=${clickedLbl ?? "?"} ` +
            `rendered=${renderedLbl ?? "none"} fillTarget=${result.fillTarget ?? "?"} route=${result.fillRouting} ` +
            `color=${JSON.stringify(state.currentColor)} shade=${state.shadingMode} gpu=${gpu} ` +
            `→ ${result.updatedFaces.length} filled / ${highlightFaces} highlighted ${match} ` +
            `[${first5}${result.updatedFaces.length > 5 ? "…" : ""}]`
          );
          useAppStore.getState().markHistoryDirty();
        }
      }
    },
    [paintFace, paintSegmentFace, updateFaceColors, isSegmentTool, activeTool, setLastPaintDebug, segmentFaceCount, confirm]
  );

  const pick = useFacePicker(meshRef, handleFacePicked);

  // The pointer listener captures the current handler for each queued input.
  // A later tool or colour change cannot reinterpret a pending dab.
  const handleFacePickedRef = useRef(handleFacePicked);
  handleFacePickedRef.current = handleFacePicked;

  // Solid dabs and complete gradient gestures share one chronological queue.
  // Preserve the active view's geometry applier if a request spans a repaint.
  const applyGradientResult = useRef(updateFaceColors);
  useLayoutEffect(() => {
    applyGradientResult.current = updateFaceColors;
  }, [updateFaceColors]);
  const applyColourPatch = useCallback((result: PaintResult | PackedPaint) => {
    if ("rgba" in result) applyPackedColors(result.updatedFaces, result.rgba);
    else applyGradientResult.current(result.updatedFaces, result.updatedColors);
  }, [applyPackedColors]);

  const tabEpoch = useAppStore(state => state.tabEpoch);
  const paintQueue = useMemo(
    () => {
      const owner = captureTabOwnership();
      const queue: SerialPaintQueue<ViewportJob> = createSerialPaintQueue<ViewportJob>(async (job) => {
        if (!isCurrentTabOwnership(owner)) return;
        if (typeof job === "function") {
          await job();
          return;
        }
        if ("hit" in job) {
          await job.apply();
          return;
        }
        const { tool, ...args } = job;
        const appliedMessage = (count: number) => tool === PaintTool.Brush
          ? t("gradient.brushApplied", Number(job.radius.toFixed(2)), count.toLocaleString())
          : t("gradient.applied", count);
        try {
          setStatusMessage(t("gradient.applying"));
          const result = await invokeViewportPaint(
            tool === PaintTool.Brush ? "gradient_brush_paint" : "gradient_fill_paint",
            args,
            owner.tabId,
          );
          if (!isCurrentTabOwnership(owner)) return;
          if (result instanceof ArrayBuffer) {
            const pending: (GradientPaintJob | GradientHit)[] = [];
            for (const edit of queue.queuedJobs()) {
              if (typeof edit !== "function") pending.push("hit" in edit ? edit.hit : edit);
            }
            const count = applyRefinedBrush(result, pending, gradientPreview.current, lassoDraft.current);
            setStatusMessage(appliedMessage(count));
            return;
          }
          if (result.updatedFaces.length > 0) {
            applyColourPatch(result);
            const state = useAppStore.getState();
            state.syncProjectionOwnership(result.hasProjectionPaint);
            state.rememberGradientContext({
              tool, stops: job.stops, radius: job.radius,
              points: job.tool === PaintTool.Brush ? job.points : [job.start, job.end],
              wholeRegion: job.tool === PaintTool.Fill && job.wholeRegion,
            });
            state.markHistoryDirty();
          }
          setStatusMessage(result.updatedFaces.length
            ? appliedMessage(result.updatedFaces.length)
            : t("gradient.noChange"));
        } catch (error) {
          if (isCurrentTabOwnership(owner)) setStatusMessage(t("paint.error", String(error)));
        } finally {
          if (job.tool === PaintTool.Brush && pendingPreview.current.delete(job.points)) {
            refreshOverlay();
            invalidate();
          }
        }
      });
      return queue;
    },
    [meshData?.tabId, tabEpoch, refreshOverlay, invalidate, applyColourPatch]
  );
  // GPU visibility changes immediately. The backend must finish already
  // released strokes with the visibility that was in effect at release.
  useLayoutEffect(() => {
    paintQueue.enqueue(() => syncHiddenLabels(Array.from(hiddenSegments)), "gesture");
    // The queue and sync command belong to the same plate epoch.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hiddenSegments, paintQueue]);
  const barrier = useMemo(() => pointerBarrier(paintQueue.whenIdle), [paintQueue]);
  const actionBlocksStroke = useCallback(() => {
    if (!paintQueue.hasPendingAction()) return false;
    const state = useAppStore.getState();
    state.setToast(state.language === "zh" ? "正在更新模型，请稍后落笔" : "Model update in progress. Try again in a moment.");
    return true;
  }, [paintQueue]);
  // A queued undo or re-cut can change the active tool or its target.
  // Reserve input from enqueue to completion, without blocking consecutive strokes.
  useLayoutEffect(() => {
    const canvas = gl.domElement;
    function guard(event: PointerEvent) {
      if (event.button !== 0 || _altHeld || event.altKey || useAppStore.getState().activeTool === "view") return;
      if (!actionBlocksStroke()) return;
      event.preventDefault();
      event.stopImmediatePropagation();
    }
    canvas.addEventListener("pointerdown", guard, true);
    return () => canvas.removeEventListener("pointerdown", guard, true);
  }, [gl, actionBlocksStroke]);
  useLayoutEffect(() => {
    const unregisterEdits = registerEditDrain(barrier.drain);
    const unregister = registerHistoryScheduler(action => {
      if (barrier.active()) {
        const state = useAppStore.getState();
        state.setToast(state.language === "zh" ? "请先松开画笔" : "Finish the current stroke first");
        return Promise.resolve();
      }
      return paintQueue.enqueueAction(async () => {
        await action();
        // Flush external colour replacements before the next queued undo or stroke.
        const state = useAppStore.getState();
        const result = state.pendingPaintResult;
        if (!result) return;
        state.setPendingPaintResult(null);
        showPaintResult();
        applyGradientResult.current(result.faces, result.colors);
        state.markHistoryDirty();
      });
    });
    return () => {
      unregister();
      unregisterEdits();
      barrier.end();
      segmentStroke.current = null;
      paintPointer.current = null;
      isPainting.current = false;
      paintQueue.cancel();
      pendingPreview.current.clear();
    };
  }, [barrier, paintQueue]);
  // Backend coalesces consecutive paint calls that share a `stroke_id` into ONE
  // undo entry. We mint a fresh id per drag (pointerdown) and reuse it for the
  // whole drag, so a single brush stroke = one undo step. The id alone delimits
  // the stroke, so a lost pointerup can never merge two drags.
  const { activeStrokeIdRef, beginStroke } = usePaintStroke();
  const enqueuePaint = useCallback((hit: GradientHit, wholeRegion = false, beginsStroke = false) => {
    const state = useAppStore.getState();
    const job = {
      origin: state.activeTool === PaintTool.Fill ? new THREE.Vector3(...hit.point) : undefined,
      radius: state.brushRadius,
      wholeRegion,
      hoveredSegment: state.hoveredSegment,
      renderedHover: renderedHighlightLabelRef.current,
      strokeId: activeStrokeIdRef.current,
      stroke: segmentStroke.current,
    };
    const apply = handleFacePickedRef.current;
    paintQueue.enqueue({ hit, apply: () => apply(hit.faceId, job) },
      beginsStroke || job.stroke ? "gesture" : "sample");
  }, [paintQueue, activeStrokeIdRef]);

  const finishStroke = useCallback(() => {
    if (!isPainting.current) return;
    isPainting.current = false;
    paintPointer.current = null;
    const stroke = segmentStroke.current;
    segmentStroke.current = null;
    // The first label can arrive after release. Close this stroke in order.
    if (stroke) paintQueue.enqueue(async () => {
      if (stroke.label != null) await finalizeSegment(stroke.label);
    }, "gesture");
    barrier.end();
  }, [barrier, paintQueue, finalizeSegment]);

  useLayoutEffect(() => { finishStroke(); }, [activeTool, gradientActive]);

  // Alt key → temporary camera rotate even while a paint/segment/lasso tool is
  // active. While held, onPointerDown early-returns (see MeshDisplay) so the
  // LEFT=ROTATE mapping takes over. Release or window-blur resets _altHeld to
  // avoid a stuck "always rotate" state. Ignored when typing in a field.
  useEffect(() => {
    const stopKeyDown = listenViewportKeydown(e => {
      if (e.key === "Alt") _altHeld = true;
    });
    const onKeyUp = (e: KeyboardEvent) => {
      if (!e.altKey) _altHeld = false;
    };
    const onBlur = () => { _altHeld = false; };
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => {
      stopKeyDown();
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
    };
  }, []);

  // Guarantee camera rotation is enabled whenever the active tool changes. This
  // is now handled by the ControlsBridge mouseButtons remap (iteration 14):
  // paint tools disable LEFT in OrbitControls and map RIGHT→rotate, so no
  // enableRotate toggling is needed here (and toggling it would wrongly block
  // the new RIGHT-drag rotate while painting).

  // Issue #24 (experience, owner request): H toggles visibility of the
  // selected region — the fast path behind the View-tool Ctrl+click select.
  // The selection is deliberately RETAINED when hiding (unlike the panel
  // eye's clearing rule): the shortcut must be able to un-hide on the next
  // press, and a hidden region renders nothing the selection could
  // contradict.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "h" && e.key !== "H") return;
      if (e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
      const { selectedSegment, hiddenSegments, setHiddenSegments, viewSelectedRegions, mergePicked } = useAppStore.getState();
      // Priority: the View-tool multi-selection; fall back to a single
      // panel-selected region. The picked group is retained either way so
      // the same keypress flips visibility back.
      const group = viewSelectedRegions.length > 0
        ? viewSelectedRegions
        : mergePicked.length > 0 ? mergePicked : selectedSegment !== null
          ? [selectedSegment]
          : [];
      if (group.length === 0) return;
      const next = toggleHiddenLabels(hiddenSegments, group);
      setHiddenSegments(next);
      const hiddenCount = group.filter((l) => next.has(l)).length;
      setStatusMessage(
        hiddenCount === group.length
          ? t("segments.hidGroup", group.length)
          : t("segments.showGroup", group.length - hiddenCount)
      );
    };
    return listenViewportKeydown(onKey);
  }, [setStatusMessage, t]);

  // Pointer events for painting + hover
  const raycastFace = useCallback((clientX: number, clientY: number): THREE.Intersection | null => {
    const mesh = meshRef.current;
    if (!mesh) return null;
    const rect = gl.domElement.getBoundingClientRect();
    const mouse = new THREE.Vector2(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      -((clientY - rect.top) / rect.height) * 2 + 1
    );
    raycaster.setFromCamera(mouse, camera);
    return visibleRaycast(raycaster, mesh)[0] ?? null;
  }, [gl.domElement, camera, raycaster]);

  // Re-pick at release. Never reuse the previous hover target after moving
  // over the gizmo, another panel, a hidden partition or another plate.
  const dragOwner = useRef<ReturnType<typeof captureTabOwnership> | null>(null);
  useEffect(() => subscribeColorDrag(({ phase, clientX, clientY, color }) => {
    if (phase === "start") dragOwner.current = captureTabOwnership();
    const owner = dragOwner.current;
    if (phase === "drop" || phase === "cancel") dragOwner.current = null;
    const canvas = gl.domElement;
    const state = useAppStore.getState();
    if (!owner || !isCurrentTabOwnership(owner) || phase === "cancel" ||
        state.isLoading || state.importBusy || state.saveBusy || state.pendingImportPath ||
        state.pendingCloseTabId != null || !meshData || meshData.texturePainting ||
        document.elementFromPoint(clientX, clientY) !== canvas || isPointerInGizmo(clientX, clientY, canvas)) {
      setDragPreview(null);
      return;
    }
    const hit = getLocalHit(clientX, clientY);
    const label = hit && meshData.segmentLabels[hit.faceIndex];
    if (!hit || label == null || !segmentIds.has(label) || state.hiddenSegments.has(label)) {
      setDragPreview(null);
      if (phase === "drop" && hit) setStatusMessage(state.language === "zh"
        ? "请先生成分区，再拖动颜色到目标区域。" : "Create regions before dropping a colour onto the model.");
      return;
    }
    if (phase !== "drop") {
      setDragPreview(prev => prev?.label === label && prev.color === color ? prev : { label, color });
      return;
    }
    setDragPreview(null);
    if (actionBlocksStroke()) return;
    const target: GradientHit = { faceId: hit.faceIndex, point: hit.point.toArray() };
    showPaintResult();
    paintQueue.enqueue({ hit: target, apply: async () => {
      const live = useAppStore.getState();
      if (live.meshData?.segmentLabels[target.faceId] !== label || live.hiddenSegments.has(label) || live.isLoading) return;
      try {
        const rgba: [number, number, number, number] = [...parseColour(color), 255];
        const result = await invokeViewportPaint("fill_segment_paint", { segmentId: label, color: rgba }, owner.tabId);
        if (result instanceof ArrayBuffer) throw new Error("Invalid region fill response");
        if (!isCurrentTabOwnership(owner)) return;
        if (result.updatedFaces.length) {
          applyColourPatch(result);
          live.syncProjectionOwnership(result.hasProjectionPaint);
          live.markHistoryDirty();
          confirm(label, hit.point, meshRef.current?.geometry.boundingSphere?.radius);
        }
        selectRegion(label, "replace");
        live.setCurrentColor(rgba);
        setStatusMessage(t("fill.done", label, result.updatedFaces.length, color));
      } catch (error) {
        if (isCurrentTabOwnership(owner)) setStatusMessage(t("fill.failed", String(error)));
      }
    } }, "gesture");
  }), [gl, meshData, getLocalHit, segmentIds, paintQueue, confirm, setStatusMessage, t, applyColourPatch, actionBlocksStroke]);

  const updateBrushCursor = useCallback((hit: THREE.Intersection | null) => {
    if (hoverInfoRef.current || (hit && isRadiusTool)) refreshOverlay();
    if (!isRadiusTool || !meshRef.current || !hit || hit.faceIndex == null) {
      hoverInfoRef.current = null;
      return;
    }
    const position = meshRef.current.worldToLocal(hit.point.clone());
    const normal = hit.face ? hit.face.normal.clone() : new THREE.Vector3(0, 0, 1);
    hoverInfoRef.current = { position, normal };
  }, [isRadiusTool, refreshOverlay]);

  // The gradient listeners stay attached through unrelated renders, including
  // Fill hover/debug updates and incrementally applied paint results.
  useLayoutEffect(() => {
    if (!gradientActive || !isGradientTool(activeTool)) return;
    const canvas = gl.domElement;
    const owner = captureTabOwnership();
    const sample = (event: Pick<PointerEvent, "clientX" | "clientY">) => {
      const { left, top, right, bottom } = canvas.getBoundingClientRect();
      const { clientX, clientY } = event;
      const hit = clientX >= left && clientX <= right && clientY >= top && clientY <= bottom
        ? raycastFace(clientX, clientY)
        : null;
      updateBrushCursor(hit);
      return gradientHit(meshRef.current, hit);
    };

    return bindGradientPointer(canvas, {
      subscribe: useAppStore.subscribe,
      brushRadius: () => useAppStore.getState().brushRadius,
      isCurrent: () => {
        const state = useAppStore.getState();
        return isCurrentTabOwnership(owner) && state.activeTool === activeTool &&
          state.isLoaded && state.gradientEnabled && !state.meshData?.texturePainting &&
          !state.isLoading && !state.importBusy && !state.saveBusy;
      },
      start: event => {
        if (_altHeld || event.altKey || event.ctrlKey || event.metaKey) return null;
        if (isPointerInGizmo(event.clientX, event.clientY, canvas)) return null;
        const start = sample(event);
        if (!start) return null;
        const state = useAppStore.getState();
        const wholeRegion = activeTool === PaintTool.Fill && event.shiftKey;
        if (activeTool === PaintTool.Fill) {
          const label = state.meshData?.segmentLabels[start.faceId];
          const hasSegment = state.meshData?.segments.some(segment => segment.id === label);
          setHoveredSegment(!wholeRegion && hasSegment ? label ?? null : null);
        }
        return startGradientGesture(activeTool, start, {
          stops: state.gradientStops,
          radius: state.brushRadius,
          wholeRegion,
        });
      },
      sample,
      preview: (gesture, reason) => {
        if (!gesture && gradientPreview.current?.tool === PaintTool.Fill && isCurrentTabOwnership(owner)) {
          setHoveredSegment(null);
        }
        if (gesture) barrier.begin();
        else barrier.end();
        gradientPreview.current = gesture;
        if (activeTool === PaintTool.Brush) refreshOverlay(gesture ? "stroke" : reason);
        else invalidate();
      },
      commit: job => {
        showPaintResult();
        if (job.tool === PaintTool.Brush) pendingPreview.current.set(job.points, job);
        paintQueue.enqueue(job, "gesture");
      },
      invalidFill: () => setStatusMessage("gradient.fillNeedsDrag"),
    });
  }, [activeTool, gl.domElement, gradientActive, invalidate, refreshOverlay, paintQueue, barrier,
    raycastFace, setHoveredSegment, setStatusMessage, updateBrushCursor]);

  useEffect(() => {
    const canvas = gl.domElement;

    const onPointerDown = (e: PointerEvent) => {
      if (e.button !== 0 || isPainting.current) return;
      const current = useAppStore.getState();
      if (current.saveBusy || current.importBusy || current.isLoading || current.pendingImportPath || current.pendingCloseTabId != null) return;
      // View-gizmo corner owns its pointers — never paint/lasso/seed from
      // there (ViewGizmo also disables OrbitControls inside the rect).
      if (isPointerInGizmo(e.clientX, e.clientY, canvas)) return;
      // Alt → temporary camera rotate always wins, even over merge picking.
      if (_altHeld) return;
      // Modifier picks and inspector rows edit the same ordered region set.
      if (e.ctrlKey || e.metaKey) {
        const hit = raycastFace(e.clientX, e.clientY);
        if (!hit || hit.faceIndex == null || !meshData?.segmentLabels) {
          if (isViewTool) selectRegion(null, "replace");
          return;
        }
        const id = meshData.segmentLabels[hit.faceIndex];
        if (id === undefined || !segmentIds.has(id)) {
          setStatusMessage(t("merge.hint"));
          return;
        }
        const next = selectRegion(id, "additive");
        setStatusMessage(next.length ? t("segments.viewSelected", next.length) : t("segments.selectionCleared"));
        return;
      }
      if (isViewTool) return;
      // Pick-for-eye sub-mode intercepts the click BEFORE the seed branch so a
      // pick can neither place nor erase a seed. Auto-exits on the first
      // committed hit — repeat picking requires re-arming the button — so a
      // Pick-active state never lingers past the click the user wanted.
      if (isSeedTool && seedPickMode) {
        const hit = getLocalHit(e.clientX, e.clientY);
        if (!hit || hit.faceIndex == null || !meshData?.segmentLabels) {
          // Off-model or unsegmented hit → clear the (stale) selection and
          // stay in pick mode for another try. Setting null here matches the
          // existing convention used by Fill in the same condition.
          selectRegion(null, "replace");
          setStatusMessage(t("seed.pickMiss"));
          return;
        }
        const lbl = meshData.segmentLabels[hit.faceIndex];
        if (lbl === undefined || !segmentIds.has(lbl)) {
          setStatusMessage(t("seed.pickMiss"));
          return;
        }
        selectRegion(lbl, "replace");
        setSeedPickMode(false); // one-shot — see comment above
        log.info("Viewport", "seed pick-mode: selected partition", { lbl });
        setStatusMessage(t("seed.picked", lbl));
        return;
      }
      if (isLassoTool) {
        setHoveredSegment(null);
        const local = getLocalHit(e.clientX, e.clientY);
        // Off-model click: let OrbitControls rotate (iteration 22 fix:
        // lasso previously blocked all LEFT=ROTATE even over empty space).
        if (!local) return;
        const hit: GradientHit = { faceId: local.faceIndex, point: local.point.toArray() };
        paintQueue.enqueue({ hit, apply: prepareLassoClick(hit) }, "gesture");
        return;
      }
      if (isSeedTool) {
        // ERASE FIRST. It is a screen-space glyph match, so it needs neither a
        // mesh hit under the cursor (markers can hang over the silhouette) nor
        // manual (non-auto) mode. Previously the auto/fuse guard returned
        // before this branch, so a visible red marker could be un-clickable.
        if (seedEraseMode) {
          eraseNearPointer(e.clientX, e.clientY);
          eraseDragRef.current = true;
          // Capture so the smear keeps firing even when the cursor leaves the
          // canvas mid-swipe (pointerup then always lands on the canvas).
          try { canvas.setPointerCapture(e.pointerId); } catch { /* not critical */ }
          return;
        }
        // Governance acceptance round 3 (#1): in auto (fuse) mode a mesh click
        // NEVER places a seed — the cursor already says so. Nudge toward the
        // manual tab instead of silently doing nothing.
        if (segmentMode === "auto") {
          setStatusMessage(t("seed.autoNoSowing"));
          return;
        }
        const local = getLocalHit(e.clientX, e.clientY);
        // Off-model click: let OrbitControls rotate.
        if (!local) return;
        // Iteration 61: allow BOTH manual seeds and suggested seeds to coexist.
        // Previously any click while suggestions existed auto-accepted the
        // nearest one and returned, so the user could never add a manual seed
        // without first clearing all suggestions. Now: only accept the nearest
        // ghost when the click is within tolerance; otherwise fall through to
        // the manual-add branch below.
        if (suggestedSeeds.length > 0) {
          let best = 0;
          let bestD = Infinity;
          for (let i = 0; i < suggestedSeeds.length; i++) {
            const s = suggestedSeeds[i];
            const d = Math.hypot(local.point.x - s.x, local.point.y - s.y, local.point.z - s.z);
            if (d < bestD) {
              bestD = d;
              best = i;
            }
          }
          const tol = dotSize * 12;
          if (bestD <= tol) {
            const picked = suggestedSeeds[best];
            const dup = seedPoints.some(
              (p) => Math.hypot(p.x - picked.x, p.y - picked.y, p.z - picked.z) <= tol
            );
            log.info("Viewport", "seed click: accepting nearest suggestion", {
              bestIndex: best,
              bestDist: bestD.toFixed(4),
              dotSize: dotSize.toFixed(4),
              tol: tol.toFixed(4),
              duplicate: dup,
              willBeSeedCount: seedPoints.length + (dup ? 0 : 1),
            });
            acceptSuggestedSeed(best);
            setStatusMessage(dup ? t("seed.acceptDup") : t("seed.accepted", seedPoints.length + 1));
            return;
          }
          // Far from every ghost marker: fall through to manual seed add so
          // manual and suggested seeds can coexist in the same session.
          log.info("Viewport", "seed click far from any ghost; adding manual seed", {
            nearestDist: bestD.toFixed(4),
            tol: tol.toFixed(4),
          });
        }
        // Seed placement is a local draft. Grow snaps the final seeds in
        // Rust; a pending brush remaps these anchors with the other hits.
        const seed = faceSeed(meshData, local.faceIndex);
        if (!seed) return;
        addSeedPoint(seed);
        setStatusMessage(t("seed.count", useAppStore.getState().seedPoints.length));
        return;
      }
      // Paint-like tools (brush/segment/fill/picker): LEFT only paints when the
      // cursor is over the model. Over empty space LEFT stays ROTATE (handled by
      // OrbitControls via the context-sensitive mapping) — so a drag on empty
      // space orbits the camera instead of painting (iteration 15, req #1). We
      // gate isPainting on the initial hit to avoid a camera fight if the drag
      // later crosses onto the model.
      const paintState = useAppStore.getState();
      const gradientSelected = isGradientTool(paintState.activeTool)
        && paintState.gradientEnabled && !paintState.meshData?.texturePainting;
      if (gradientSelected) return;
      const hit = gradientHit(meshRef.current, raycastFace(e.clientX, e.clientY));
      if (!hit) return;
      if (!isSegmentTool && activeTool !== PaintTool.Eyedropper) showPaintResult();
      segmentStroke.current = isSegmentTool ? { painted: new Set() } : null;
      barrier.begin();
      paintPointer.current = e.pointerId;
      beginStroke();
      isPainting.current = true;
      // Capture the pointer so pointerup fires on the canvas even when the
      // cursor is released OUTSIDE it.
      try { canvas.setPointerCapture(e.pointerId); } catch { /* not critical */ }
      // Shift + fill click → explicit whole-connected-region flood (the escape
      // hatch that keeps the pre-iteration-18 behaviour reachable, M3).
      enqueuePaint(hit, activeTool === "fill" && e.shiftKey, true);
    };

    const onPointerMove = (e: PointerEvent) => {
      // Smear erase: while the eraser is held down, every sampled position
      // wipes the seeds it passes over (acceptance round 6 #1).
      if (eraseDragRef.current && seedEraseMode) {
        // Same screen-space match as the click. No raycast: a smear must also
        // erase markers that hang off the silhouette or off the surface, and
        // the world-hit/local-seed mix here was the 100%-miss bug (round 8).
        eraseNearPointer(e.clientX, e.clientY);
        return;
      }
      if (isPainting.current) {
        // Fill and eyedropper tools only act on the initial click, not drag.
        if (paintPointer.current !== e.pointerId || activeTool === "fill" || activeTool === "picker") return;
        // One raycast serves BOTH painting and the brush-cursor ring (no second
        // O(F) pass). Paints are serialized via enqueuePaint so overlapping brush
        // strokes apply in cursor order — fixes "color not following the cursor"
        // from out-of-order async Tauri writes (iteration 15, req #2).
        const hit = raycastFace(e.clientX, e.clientY);
        updateBrushCursor(hit && hit.faceIndex != null ? hit : null);
        const local = gradientHit(meshRef.current, hit);
        if (local) enqueuePaint(local);
        return;
      }

      // View navigation never picks on hover. Modifier-click selection
      // still raycasts at pointer-down. Skip hover during camera gestures.
      if (isViewTool || (e.buttons & 6) || _altHeld) {
        updateBrushCursor(null);
        return;
      }

      // View-gizmo corner: treat as empty space — no hover raycast, no lasso
      // preview, no brush ring — so the gizmo never drives paint state.
      // (Deliberately AFTER the isPainting branch: a drag that started on the
      // model keeps painting while it sweeps across the corner.)
      if (isPointerInGizmo(e.clientX, e.clientY, canvas)) {
        updateBrushCursor(null);
        if (overModelRef.current) {
          overModelRef.current = false;
          applyCameraButtons();
        }
        if (useAppStore.getState().hoveredSegment !== null) setHoveredSegment(null);
        if (isLassoTool) {
          setLassoPreview(null);
          setLassoClosing(false);
        }
        return;
      }

      // Lasso: show rubber-band preview; snap to nearest vertex of hit face.
      if (isLassoTool) {
        const hit = getLocalHit(e.clientX, e.clientY);
        if (!hit) {
          setLassoPreview(null);
          setLassoClosing(false);
          setLassoSnap(null);
          lassoSnapRef.current = null;
          overModelRef.current = false; // iteration 22: refresh so OrbitControls can rotate
          applyCameraButtons();
          return;
        }
        overModelRef.current = true; // iteration 22: refresh so LEFT is correctly disabled
        applyCameraButtons();
        setLassoPreview(hit.point);

        // Compute the snap FIRST so the closing detection below uses the
        // CURRENT snap, not the stale one written by the previous pointermove.
        //
        // Bug fixed (iteration 42): the closing detection used to read
        // `lassoSnapRef.current` AFTER this block wrote to it — meaning the
        // "ready to close" preview was driven by the previous hover's snap.
        // After placing 2 points the user would move the cursor away from the
        // start, but the stale snap (cached from when they were hovering near
        // the start) was still within `closeThreshold`, so the yellow "ready
        // to close" line lit up even though the cursor was nowhere near the
        // start. On thin edges this got worse: the snap algorithm can fall
        // through to a vertex far from the click (Tier 4 global nearest when
        // the same-side check rejects every Tier 1/2 candidate), so even a
        // fresh snap could trigger a false closing preview and leave the 3rd
        // point visually unpickable (the user could still click — the click
        // path uses the backend snap, which on the wire is identical, so
        // the bug was purely a misleading preview).
        //
        // Fix (iteration 42 + 43): compute the snap here, then use it for
        // closing detection ONLY when (a) it is genuinely close to the current
        // hit point — a snap farther than ~4× closeThreshold is a Tier-4
        // fallback, not a real same-side vertex — AND (b) the snapped vertex
        // is topologically near the start vertex (same vertex or face-sharing
        // neighbour). (b) is the stronger guard from iteration 43: tracing a
        // thin cable can bring a point within closeThreshold of the start in
        // SPACE while it is many faces away along the feature — that must stay
        // an ADD, not a CLOSE. The preview therefore mirrors exactly what a
        // click will commit.
        const verts = meshData?.vertices;
        let snap: { point: THREE.Vector3; vertexIndex: number } | null = null;
        if (verts && vertexData) {
          snap = nearestVertexLocalOnFace(
            verts,
            meshData.faces,
            hit.point,
            hit.faceIndex,
            hit.normal,
            vertexData
          );
          const snapPoint = snap?.point ?? null;
          if (snapPoint && (!lassoSnapRef.current || snapPoint.distanceTo(lassoSnapRef.current) > 1e-6)) {
            lassoSnapRef.current = snapPoint.clone();
            setLassoSnap(snapPoint);
          }
        }

        const start = lassoDraft.current.points[0];
        if (start && lassoDraft.current.points.length >= 2) {
          // Mirror the click closure EXACTLY: use the same-side snapped vertex
          // the click will commit (frontend `nearestVertexLocalOnFace` is a
          // line-for-line mirror of the backend snap, so snap.point == the
          // backend's res.snapped). Fall back to the raw hit point ONLY when
          // the snap is unavailable — never when it merely seems far, because
          // that reintroduces the hover/click disagreement that made the yellow
          // "ready to close" line lie (iteration 44: the topological 1-ring
          // guard from iteration 43 is retired — it blocked every genuine
          // return-to-start because the closing vertex is topologically N-ring
          // from the start yet spatially close).
          const spatialPoint = snap?.point ?? hit.point;
          setLassoClosing(spatialPoint.distanceTo(start) < closeThreshold);
        } else {
          setLassoClosing(false);
        }
        return;
      }

      // Partition hover reporting + brush cursor: share ONE raycast (was 2× O(F)
      // per pointermove — the #1 perf hotspot). Both need hits[0].faceIndex; we
      // raycast once then branch.
      if (!isPainting.current && !isLassoTool && geometry && meshRef.current && meshData) {
        const rect = canvas.getBoundingClientRect();
        const mouse = new THREE.Vector2(
          ((e.clientX - rect.left) / rect.width) * 2 - 1,
          -((e.clientY - rect.top) / rect.height) * 2 + 1
        );
        raycaster.setFromCamera(mouse, camera);
        const hits = visibleRaycast(raycaster, meshRef.current);

        // (0) Track whether the cursor is over the model. Drives the
        // context-sensitive LEFT mapping (paint on model vs rotate on empty,
        // iteration 15 req #1). Reuses the raycast we just did — no extra pass.
        const nowOver = hits.length > 0;
        if (nowOver !== overModelRef.current) {
          overModelRef.current = nowOver;
          applyCameraButtons();
        }

        // (a) Partition hover — ONLY runs when `isHighlightTool` (see gate above);
        //     for brush/view/etc. this whole block is skipped. Hover MUST follow
        //     the cursor (iteration 35): whatever real region is under the pointer
        //     becomes the highlight, so moving onto another partition re-highlights
        //     it instead of freezing on a previously hovered segment. Giant
        //     segments are highlighted in O(1) via the shader uniform (option B),
        //     so there is no performance reason to silence them.
        //
        //     The ONLY exception is iter30 v7: a TINY auto "crumb" (a few faces of
        //     the old seg=0 left after drawing a large manual region) must not
        //     steal focus from the manual segment the user is clearly working in,
        //     because hovering a 1-face crumb then clicking Fill would target the
        //     wrong partition. A real region — even an auto one with meaningful
        //     face count — always wins (see `isCrumb` test in the body below).
        // Only tools that target a partition compute/show the hover highlight
        // (option B). For brush/view/etc. this block is skipped entirely — no
        // segmentLabels lookup, no setHoveredSegment store churn, no per-move
        // setHoverProbe re-render. That store churn on EVERY pointermove was the
        // all-tools stutter: gating it off lets brush drag stay at 60fps.
        if (isHighlightTool) {
        const prevHover = useAppStore.getState().hoveredSegment;
        const prevIsManual = prevHover != null && prevHover >= MANUAL_SEGMENT_OFFSET;
        // Default to null when the cursor is over no real segment (hit nothing, or
        // the face under it has no partition). This lets the highlight clear when
        // you move off the model instead of freezing on the last segment. The
        // old last-valid hover cache is gone — fill targeting reads the clicked
        // face's own label, so a null highlight can never redirect a fill.
        let nextHover: number | null = null;
        if (hits.length > 0 && hits[0].faceIndex != null) {
          const lbl = meshData.segmentLabels[hits[0].faceIndex];
          if (lbl !== undefined && segmentIds.has(lbl)) {
            // Hover MUST follow the cursor (iteration 35 fix): whatever real region
            // is under the pointer becomes the highlight. The only exception is the
            // iter30 v7 case — a TINY auto "crumb" (a few faces of the old seg=0
            // left after a large manual draw) must not steal focus from a manual
            // region the user is clearly working in. A real region, even an auto
            // one, always wins, so moving onto another partition re-highlights it
            // instead of freezing on the manual one.
            const isCrumb = lbl < MANUAL_SEGMENT_OFFSET && (segmentFaceCount.get(lbl) ?? 0) < crumbFaceMax;
            nextHover = activeTool !== "fill" && prevIsManual && isCrumb ? prevHover : lbl;
          }
        }
        if (useAppStore.getState().hoveredSegment !== nextHover) {
          setHoveredSegment(nextHover);
        }

        // iter30 PROBE: live hover-state trace, visible in release build HUD.
        // Shows exactly what each pointermove does to hoveredSegment so we stop
        // guessing. Key fields:
        //   store  = hoveredSegment read from store at frame start (prevHover)
        //   ray    = faceIndex hit by raycast this frame
        //   seg    = meshData.segmentLabels[ray] (segment under cursor)
        //   next   = value written to store this frame
        //   blk    = auto-seg was blocked from overwriting a manual seg (sticky)
        {
          const rayFace = hits.length > 0 ? hits[0].faceIndex : -1;
          const segUnder = rayFace != null && rayFace >= 0 && meshData ? (meshData.segmentLabels?.[rayFace] ?? undefined) : undefined;
          const blocked = prevIsManual && segUnder !== undefined && segUnder < MANUAL_SEGMENT_OFFSET && (segmentFaceCount.get(segUnder) ?? 0) < crumbFaceMax;
          if (useAppStore.getState().showViewportDiagnostics) setHoverProbe(
            `[HOVER] store=${prevHover ?? "null"} ray=${rayFace} seg=${segUnder ?? "?"} ` +
            `inSeg=${segUnder !== undefined && segmentIds.has(segUnder)} ` +
            `next=${nextHover ?? "null"} ${blocked ? "BLOCKED(auto→manual)" : ""}`
          );
        }
        } // end isHighlightTool gate

        // (b) Brush cursor — only for brush tools in paint view. Reuses the
        // single raycast above (no second O(F) pass). During a paint drag the
        // drag branch updates hoverInfoRef the same way, so the ring tracks the
        // cursor while drawing (fixes "ring at A, paint at B" disconnect).
        updateBrushCursor(hits.length > 0 ? hits[0] : null);
        return; // ← early return: skip the old separate brush-cursor raycast below
      }

      // Merged raycast path above handles all hover/brush-cursor cases.
    };

    const onPointerUp = (e: PointerEvent) => {
      eraseDragRef.current = false;
      if (paintPointer.current === e.pointerId) finishStroke();
      if (canvas.hasPointerCapture?.(e.pointerId)) canvas.releasePointerCapture(e.pointerId);
    };

    const onPointerLeave = (e: PointerEvent) => {
      if (paintPointer.current === e.pointerId && !canvas.hasPointerCapture?.(e.pointerId)) finishStroke();
      if (isLassoTool) {
        setLassoPreview(null);
        setLassoClosing(false);
        setLassoSnap(null);
        lassoSnapRef.current = null;
      }
      if (hoverInfoRef.current) refreshOverlay();
      hoverInfoRef.current = null;
      setHoveredSegment(null);
      overModelRef.current = false; // iteration 22: reset so OrbitControls can rotate
      applyCameraButtons();
    };

    // Ctrl+Wheel over the model resizes the brush (iteration 15, req #3). Intercept
    // on the canvas' PARENT with capture:true so this runs in the capture phase
    // BEFORE OrbitControls' bubble-phase wheel listener on the canvas, letting us
    // stopPropagation + preventDefault to suppress zoom. (Attaching capture on
    // the canvas itself does NOT preempt a same-element listener registered
    // earlier — confirmed against three-stdlib OrbitControls, REFUTE P3.)
    const onWheel = (e: WheelEvent) => {
      // No brush resizing from the gizmo corner (wheel there is dead space —
      // ViewGizmo keeps OrbitControls disabled inside its rect).
      if (isPointerInGizmo(e.clientX, e.clientY, canvas)) return;
      if (e.ctrlKey && isRadiusTool && overModelRef.current) {
        e.preventDefault();
        e.stopPropagation();
        const cur = useAppStore.getState().brushRadius;
        const next = Math.min(200, Math.max(0.5, cur - e.deltaY * 0.02));
        useAppStore.getState().setBrushRadius(next);
        setStatusMessage(t("brush.sizeStatus", formatBrushRadius(next)));
      }
    };
    const wheelTarget = canvas.parentElement ?? canvas;
    wheelTarget.addEventListener("wheel", onWheel, { capture: true });

    canvas.addEventListener("pointerdown", onPointerDown);
    canvas.addEventListener("pointermove", onPointerMove);
    canvas.addEventListener("pointerup", onPointerUp);
    canvas.addEventListener("pointerleave", onPointerLeave);
    canvas.addEventListener("pointercancel", onPointerUp);
    canvas.addEventListener("lostpointercapture", onPointerUp);
    window.addEventListener("blur", finishStroke);

    return () => {
      wheelTarget.removeEventListener("wheel", onWheel, { capture: true });
      canvas.removeEventListener("pointerdown", onPointerDown);
      canvas.removeEventListener("pointermove", onPointerMove);
      canvas.removeEventListener("pointerup", onPointerUp);
      canvas.removeEventListener("pointerleave", onPointerLeave);
      canvas.removeEventListener("pointercancel", onPointerUp);
      canvas.removeEventListener("lostpointercapture", onPointerUp);
      window.removeEventListener("blur", finishStroke);
    };
  }, [refreshOverlay, isViewTool, gl.domElement, pick, handleFacePicked, enqueuePaint, paintQueue, lassoDraft, barrier, finishStroke, activeTool, gradientActive, raycastFace, updateBrushCursor, isBrushTool, isRadiusTool, isSegmentTool, isLassoTool, isSeedTool, isHighlightTool, segmentView, geometry, raycaster, camera, getLocalHit, prepareLassoClick, closeThreshold, dotSize, meshData, vertexData, segmentIds, setHoveredSegment, addSeedPoint, seedPoints, clearSeedPoints, seedEraseMode, removeSeedPoint, setSeedEraseMode, seedPickMode, setSeedPickMode, suggestedSeeds, acceptSuggestedSeed, eraseNearPointer]);

  // Show lasso usage hint when the tool is selected.
  useEffect(() => {
    if (isLassoTool) setStatusMessage(t("lasso.hint"));
  }, [isLassoTool, setStatusMessage, t]);

  // Show seed usage hint when the seed tool is selected.
  useEffect(() => {
    if (!isSeedTool) return;
    const hint = t(segmentMode === "auto" ? "seed.modeAutoHint" : "seed.hint");
    setStatusMessage(hint);
    return () => {
      if (useAppStore.getState().statusMessage === hint) setStatusMessage("status.ready");
    };
  }, [isSeedTool, segmentMode, setStatusMessage, t]);

  // Escape closes the seed editor without losing placed points.
  useEffect(() => {
    if (!isSeedTool) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Backspace") {
        e.preventDefault();
        clearSeedPoints();
        setSeedEraseMode(false);
        setStatusMessage(t("seed.clear"));
      }
    };
    return listenViewportKeydown(onKey);
  }, [isSeedTool, clearSeedPoints, setSeedEraseMode, setStatusMessage, t]);

  // Lasso keyboard:
  //   Esc          → clear the whole in-progress loop
  //   Backspace    → remove the last selected point (finer than Esc)
  //   Ctrl/Cmd+Z   → undo: pop last point if a loop is active, otherwise
  //                  revert the last finalized manual region (backend)
  useEffect(() => {
    if (!isLassoTool) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (hasLassoDraft) {
          e.preventDefault();
          clearLasso();
          setStatusMessage(t("lasso.cancelled"));
        }
        return;
      }
      if (e.key === "Backspace") {
        e.preventDefault();
        popLassoPoint();
        return;
      }
      if (e.key === "Enter") {
        e.preventDefault();
        paintQueue.enqueue(prepareLassoClose(), "gesture");
        return;
      }
      // Ctrl/Cmd+Z / Ctrl/Cmd+Y / Ctrl/Cmd+Shift+Z are handled by the global
      // undo/redo effect below so paint-stroke undo/redo works outside lasso.
    };
    return listenViewportKeydown(onKey);
  }, [isLassoTool, hasLassoDraft, popLassoPoint, setStatusMessage, t, prepareLassoClose, clearLasso, paintQueue]);

  // Global undo/redo — covers paint strokes AND lasso regions, and works in any
  // tool (undo of a paint stroke while View tool is active, etc.):
  //   Ctrl/Cmd+Z       → undo (lasso point if a loop is open → last lasso region
  //                      → last paint/segment stroke)
  //   Ctrl/Cmd+Y       → redo paint stroke
  //   Ctrl/Cmd+Shift+Z → redo paint stroke
  // Ignored while typing in a text field so normal editing is unaffected.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const command = commandForKey(e);
      if (command !== "undo" && command !== "redo") return;
      e.preventDefault();
      if (e.repeat) return;
      if (command === "redo") void historyRedo();
      else void historyUndo();
    };
    return listenViewportKeydown(onKey);
  }, [historyUndo, historyRedo, setStatusMessage, t]);

  if (!geometry) return null;

  return (
    <group rotation={[-Math.PI / 2, 0, 0]}>
      <mesh ref={meshRef} geometry={geometry}>
        {/* Small depth bias keeps visible boundary strokes clear without exposing back edges. */}
        {shadingMode === "flat" ? (
          <meshBasicMaterial vertexColors side={THREE.DoubleSide} ref={assignHighlightMaterial}
            toneMapped={false} polygonOffset polygonOffsetFactor={1} polygonOffsetUnits={1} />
        ) : (
          <meshPhongMaterial vertexColors side={THREE.DoubleSide} ref={assignHighlightMaterial}
            toneMapped={false} polygonOffset polygonOffsetFactor={1} polygonOffsetUnits={1}
            specular="#292d34" shininess={15} />
        )}
      </mesh>
      {gradientActive && (activeTool === PaintTool.Fill || savedGradientGuide) && (
        <GradientGuide preview={gradientPreview} saved={savedGradientGuide} />
      )}
      {/* Paint view: highlight ONLY the segment under the cursor (near
          highlight). The just-created partition does NOT stay highlighted here —
          it lights up when you hover near it, which is the requested behavior.
          The highlight is now drawn by the shader (option B) on the main mesh, so
          even a whole-model partition highlights instantly. SegmentOutline still
          draws the crisp boundary. */}
      {!segmentView && !previewingColor && renderedHighlightLabel !== null && !mergePicked.includes(renderedHighlightLabel) && meshData && edgeMap && (
        <>
          <SegmentOutline labels={[renderedHighlightLabel]} edgeMap={edgeMap} />
        </>
      )}
      {/* Segment view: always highlight the selected segment (fill + outline);
          when the cursor nears a DIFFERENT partition, show that partition's
          outline so the user can see what they are about to operate on. */}
      {segmentView && !previewingColor && meshData && edgeMap && (
        <>
          {renderedHighlightLabel !== null && !mergePicked.includes(renderedHighlightLabel) && (
            <>
              <SegmentOutline labels={[renderedHighlightLabel]} edgeMap={edgeMap} />
            </>
          )}
          {hoveredSegment !== null && hoveredSegment !== renderedHighlightLabel && hoveredSegment !== selectedSegment && !mergePicked.includes(hoveredSegment) && (
            <SegmentOutline labels={[hoveredSegment]} edgeMap={edgeMap} />
          )}
        </>
      )}
      {/* Merge multi-select outlines (issue #16): mergePicked[0] keeps the
          anchor colour, the rest get the secondary colour. Gated only by the
          selection itself so it stays visible in BOTH paint and segment view,
          regardless of the active tool. */}
      {mergePicked.length > 0 && meshData && edgeMap && (
        <SegmentOutline labels={mergePicked} edgeMap={edgeMap} />
      )}
      {/* Issue #23: outline of every face carrying the hovered used colour —
          visible in both views, independent of the per-label outlines. */}
      {usedColourFaces && usedColourFaces.length > 0 && meshData && edgeMap && (
        <FaceSetOutline faces={usedColourFaces} edgeMap={edgeMap} />
      )}
      {/* Issue #24: outline of the View-tool Ctrl-multi-selection (anchor
          colour first, the rest secondary) — without this the selection had
          NO viewport feedback and read as "cannot select" (acceptance round
          7 feedback #2). */}
      {viewSelectedRegions.length > 0 && meshData && edgeMap && (
        <SegmentOutline labels={viewSelectedRegions} edgeMap={edgeMap} />
      )}
      {/* Issue #29 governance (acceptance round 4): outline the whole hovered
          paint stroke — every face the brush pass touched, variants included. */}
      {paintSourceHoverFaces && paintSourceHoverFaces.length > 0 && meshData && edgeMap && (
        <FaceSetOutline faces={paintSourceHoverFaces} edgeMap={edgeMap} />
      )}
      {/* Lasso overlay (manual region selection) */}
      {(lassoPoints.length > 0 || lassoPreview || lassoSnap) && (
        <LassoOverlay
          points={lassoPoints}
          preview={lassoPreview}
          closing={lassoClosing}
          dotSize={dotSize}
          snap={lassoSnap}
        />
      )}
      {/* Seed markers for the seeded-watershed tool — iteration 63 unified
          "sapling" glyph for BOTH committed (manual) seeds and suggested
          (ghost) seeds. Committed = solid green (red in eraser mode);
          suggested = magenta + translucent + always-on-top (depthTest off) so
          recommendations stay visible against any surface (iter57 requirement).
          The sapling is far smaller than the old magenta-sphere + white-cross
          combo that read as "too thick". Shape is identical for both; only
          colour/opacity/depthTest differ (see SeedMarker). */}
      {isSeedTool && (
        <>
          <SeedMarkers seeds={seedPoints} ghost={false} erase={seedEraseMode} size={seedMarkerSize} />
          <SeedMarkers seeds={suggestedSeeds} ghost erase={false} size={seedMarkerSize} />
        </>
      )}
      <BoundaryLines regions={planarRegions} color="#22d3ee" visible={planarRegionsVisible} />
      <BoundaryLines regions={multiviewRegions} color="#fb923c" visible={multiviewRegionsVisible} />
      <BoundaryLines regions={crossSectionRegions} color="#84cc16" visible={crossSectionRegionsVisible} />
      {/* Layer 5 (docs/10) eye-region semantic overlays. Each semantic class gets
          its own colour so the four sub-regions read at a glance:
          Globe=amber, Sclera=pink, Eyelid=indigo, Socket=teal. All three draws
          are gated by `eyeRegionsVisible` so the Solo toggle hides them together. */}
      <BoundaryLines regions={eyeRegions.filter((r) => r.semantic === "globe")} color="#fbbf24" visible={eyeRegionsVisible} />
      <BoundaryLines regions={eyeRegions.filter((r) => r.semantic === "sclera")} color="#ec4899" visible={eyeRegionsVisible} />
      <BoundaryLines regions={eyeRegions.filter((r) => r.semantic === "eyelid")} color="#6366f1" visible={eyeRegionsVisible} />
      <BoundaryLines regions={eyeRegions.filter((r) => r.semantic === "socket")} color="#14b8a6" visible={eyeRegionsVisible} />
    </group>
  );
}

// ─── Unified seed markers (iteration 63) ─────────────────────────
// A small "sapling": a seed sphere, a thin stem, two leaf dots. The whole
// glyph is billboarded to face the camera so it reads as a tidy seedling from
// any angle. Same shape for committed and suggested; only colour/opacity/
// depthTest differ — committed green, eraser red, suggested magenta + on-top.
// Acceptance round 2, feedback #3 (seed-count jank): every marker used to
// own 4 geometries + 4 materials + its OWN useFrame billboard pass. Dozens of
// seeds meant hundreds of GPU resources and a useFrame callback per seed on
// every frame. Now the geometries and the three colour materials are SHARED
// module singletons (unit-sized, scaled per mesh), and billboarding happens
// in ONE useFrame inside <SeedMarkers> over a shared ref list.
const SEED_GEOMETRY = {
  sphere: new THREE.SphereGeometry(1, 10, 10),
  stem: new THREE.CylinderGeometry(0.16, 0.16, 2, 6),
  leaf: new THREE.SphereGeometry(0.385, 8, 8),
};
const seedMaterialCache = new Map<string, THREE.MeshBasicMaterial>();
function seedMaterial(ghost: boolean, erase: boolean): THREE.MeshBasicMaterial {
  const key = `${ghost}-${erase}`;
  let m = seedMaterialCache.get(key);
  if (!m) {
    const color = erase ? "#ff4d4f" : ghost ? "#ff2bd6" : "#3ddc84";
    m = new THREE.MeshBasicMaterial({
      color,
      depthTest: !ghost, // ghosts always visible (iter57)
      transparent: ghost,
      opacity: ghost ? 0.85 : 1,
    });
    seedMaterialCache.set(key, m);
  }
  return m;
}

function SeedMarker({
  pos,
  size,
  ghost,
  erase,
  register,
}: {
  pos: [number, number, number];
  size: number;
  ghost: boolean;
  erase: boolean;
  register: (g: THREE.Group | null) => void;
}) {
  const ref = useRef<THREE.Group>(null);
  useEffect(() => {
    register(ref.current);
    return () => register(null);
  }, [register]);
  const mat = seedMaterial(ghost, erase);
  const renderOrder = ghost ? 20 : 0;
  const r = size;
  const stemH = size * 2.0;
  const stemR = size * 0.16;
  const leafR = size * 0.55;
  return (
    <group position={pos}>
      <group ref={ref}>
        <mesh geometry={SEED_GEOMETRY.sphere} scale={r} renderOrder={renderOrder} material={mat} />
        <mesh geometry={SEED_GEOMETRY.stem} scale={size} position={[0, r + stemH / 2, 0]} renderOrder={renderOrder} material={mat} />
        <mesh geometry={SEED_GEOMETRY.leaf} scale={size} position={[leafR, r + stemH, 0]} renderOrder={renderOrder} material={mat} />
        <mesh geometry={SEED_GEOMETRY.leaf} scale={size} position={[-leafR, r + stemH, 0]} renderOrder={renderOrder} material={mat} />
      </group>
    </group>
  );
}

function SeedMarkers({
  seeds,
  ghost,
  erase,
  size,
}: {
  seeds: { x: number; y: number; z: number }[];
  ghost: boolean;
  erase: boolean;
  size: number;
}) {
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const lastCountRef = useRef<number>(-1);
  // One billboard pass for ALL markers (was: one useFrame per seed).
  const groupsRef = useRef<Set<THREE.Group>>(new Set());
  const register = useCallback((g: THREE.Group | null) => {
    if (g) groupsRef.current.add(g);
    else {
      // Removal happens on unmount; the Set may hold a dead group until the
      // next pass — prune entries whose parents detached (r3f nulls nothing
      // here, so filter by presence in the scene graph on each sweep).
      groupsRef.current = new Set([...groupsRef.current].filter((g2) => g2.parent));
    }
  }, []);
  // Scratch quaternions for the world-space billboard (module-level reuse is
  // unsafe — several marker sets render at once — so they are per-component).
  const _billboardParentQuat = useMemo(() => new THREE.Quaternion(), []);
  const _billboardChildQuat = useMemo(() => new THREE.Quaternion(), []);
  useFrame(({ camera: cam }) => {
    if (!cam) return;
    // True world-space billboard. These groups sit inside the model's
    // -π/2-about-X group, so writing the camera's WORLD quaternion into this
    // CHILD left the sapling 90° off: the stem/leaves rotated into the mesh
    // and were depth-culled, so the marker read as a bare dot (~2px) instead
    // of the glyph the hit test is sized against. Compose the parent out:
    //   child_local = parent_world⁻¹ · camera_world
    // (The anchor `<group position={pos}>` above owns the position — this only
    // fixes orientation, never where the seed is.)
    groupsRef.current.forEach((g) => {
      if (!g.parent) {
        groupsRef.current.delete(g);
        return;
      }
      g.parent.getWorldQuaternion(_billboardParentQuat);
      _billboardChildQuat.copy(cam.quaternion);
      _billboardParentQuat.invert().multiply(_billboardChildQuat);
      g.quaternion.copy(_billboardParentQuat);
    });
  });
  if (seeds.length !== lastCountRef.current) {
    log.info("Viewport", ghost ? "GhostSeedMarkers rendering new suggestion set" : "ManualSeedMarkers rendering", {
      count: seeds.length,
      size,
      first: seeds[0]
        ? { x: seeds[0].x.toFixed(3), y: seeds[0].y.toFixed(3), z: seeds[0].z.toFixed(3) }
        : null,
    });
    lastCountRef.current = seeds.length;
  }
  return (
    <>
      {seeds.map((p, i) => (
        <SeedMarker
          key={`${ghost ? "sug" : "m"}-${i}`}
          pos={[p.x, p.y, p.z]}
          size={size}
          ghost={ghost}
          erase={erase}
          register={register}
        />
      ))}
    </>
  );
}

// ─── Region boundaries (Layer 1 planar + Layer 2 cross-section + Layer 3
// multiview, docs/09) ─────────────────────────────────────────────────────
// Outlines detected regions with line segments so the user can SEE the patches
// before accepting their seeds. Purely a visual aid fed by `planarRegions`
// (cyan, Layer 1), `crossSectionRegions` (green, Layer 2 — feature
// cross-sections, visual-only evidence), or `multiviewRegions` (orange, Layer
// 3); it never mutates the mesh. Each region's `boundaryEdges` is a list of 3D
// segments `[[x,y,z],[x,y,z]]`, flattened into one shared BufferGeometry.
function BoundaryLines({
  regions,
  color,
  visible = true,
}: {
  regions: { boundaryEdges: number[][][] }[];
  color: string;
  visible?: boolean;
}) {
  const geometry = useMemo(() => {
    const pts: number[] = [];
    for (const r of regions) {
      for (const e of r.boundaryEdges) {
        const a = e[0];
        const b = e[1];
        if (a && b && a.length === 3 && b.length === 3) {
          pts.push(a[0], a[1], a[2], b[0], b[1], b[2]);
        }
      }
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3));
    return g;
  }, [regions]);
  useEffect(() => () => geometry.dispose(), [geometry]);
  if (!visible || regions.length === 0) {
    return null;
  }
  return (
    <lineSegments geometry={geometry} renderOrder={15}>
      <lineBasicMaterial color={color} depthTest={false} transparent opacity={0.9} />
    </lineSegments>
  );
}

// ─── Scene Lighting ───────────────────────────────────────────────
function SceneSetup() {
  return (
    <>
      <hemisphereLight args={["#f4f8ff", "#cdd4e5", 1.55]} />
      <directionalLight position={[-4, 8, 6]} color="#fff8ef" intensity={2.35} />
      <directionalLight position={[7, 2, 3]} color="#edf4ff" intensity={.87} />
      <directionalLight position={[1, 5, -7]} color="#e0edff" intensity={1.52} />
    </>
  );
}

// ─── Progress Bar UI ──────────────────────────────────────────────
// Two consumers feed the bar: the mesh loader emits `import-progress` and the
// segmentation pipeline emits `segment-progress`. Both flip the same
// `isLoading` flag, but each writes to its own slice of the store; the
// `loadingKind` discriminator (set by whichever listener fired last) picks
// which slice to render. The segment slice drives a canonical "Stage X/Y"
// plan so the user sees the algorithm's logical phases ("Measure angles",
// "Group regions", …) rather than the raw stage string the backend ships.
//
function ProgressBar() {
  const t = useT();
  const isLoading = useAppStore((s) => s.isLoading);
  const loadingKind = useAppStore((s) => s.loadingKind);
  const importProgress = useAppStore((s) => s.importProgress);
  const importStage = useAppStore((s) => s.importStage);
  const segmentProgress = useAppStore((s) => s.segmentProgress);
  const segmentStage = useAppStore((s) => s.segmentStage);
  // The active algorithm kind for the current segmentation. Falls back to
  // curvatureKMeans to match the toolbar's import default. `lastSegmentKind`
  // is a legacy persisted value: the Intelligent Segmentation panel that
  // wrote it was retired (its role lives on in the SeedPanel auto-fuse flow),
  // so this reflects whatever was persisted before that removal.
  const segmentKind = useAppStore((s) => s.lastSegmentKind) ?? "curvatureKMeans";

  if (!isLoading) return null;

  const isSegment = loadingKind === "segment";
  const rawFraction = isSegment ? segmentProgress : importProgress;
  const pct = Math.round(rawFraction * 100);

  let stageLine: string;
  let indeterminate = false;
  if (isSegment && segmentStage === "recut") {
    stageLine = t("cmd.resegment.working");
    indeterminate = true;
  } else if (isSegment) {
    const st = resolveSegmentStage(segmentKind, segmentStage);
    if (st.done) {
      stageLine = t("segStage.done");
    } else {
      stageLine = `${t("segStage.header")} ${st.index}/${st.total} · ${t(st.labelKey)}`;
    }
    indeterminate = st.indeterminate;
  } else {
    stageLine = importStage || t("view.loading");
  }

  return (
    <div className="workspace-progress" style={progressStyles.overlay}>
      <div style={progressStyles.card}>
        <div style={progressStyles.spinner} aria-hidden>
          <div className={indeterminate ? undefined : "workspace-progress__spinner"} style={progressStyles.spinnerRing} />
        </div>
        <div style={progressStyles.stageText}>{stageLine}</div>
        <div style={progressStyles.barOuter} role="progressbar" aria-label={stageLine}
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={indeterminate ? undefined : pct}>
          {indeterminate ? (
            <div className="workspace-progress__indeterminate" style={progressStyles.barIndeterminate} />
          ) : (
            <div
              style={{
                ...progressStyles.barInner,
                width: `${pct}%`,
              }}
            />
          )}
        </div>
        <div style={progressStyles.pctText}>
          {indeterminate ? "…" : `${pct}%`}
        </div>
      </div>
    </div>
  );
}

const progressStyles: Record<string, React.CSSProperties> = {
  overlay: {
    position: "absolute",
    top: 0, left: 0, right: 0, bottom: 0,
    background: "var(--overlay-bg, rgba(0,0,0,0.6))",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    zIndex: 10,
  },
  card: {
    background: "var(--bg-root, #1e1e1e)",
    borderRadius: 12,
    padding: "24px 32px",
    textAlign: "center",
    minWidth: 280,
    boxShadow: "0 4px 24px var(--shadow, rgba(0,0,0,0.3))",
  },
  spinner: {
    position: "relative",
    width: 40,
    height: 40,
    margin: "0 auto 14px",
  },
  // The accent arc stays visible when motion is disabled.
  spinnerRing: {
    width: 40,
    height: 40,
    borderRadius: "50%",
    border: "4px solid var(--border-strong, #333333)",
    borderTopColor: "var(--accent, #4a9eff)",
    boxSizing: "border-box",
  },
  stageText: {
    color: "var(--text-1, #cccccc)",
    fontSize: 14,
    marginBottom: 12,
    minHeight: 20,
  },
  barOuter: {
    position: "relative",
    width: "100%",
    height: 8,
    background: "var(--border-strong, #333333)",
    borderRadius: 4,
    overflow: "hidden",
  },
  barInner: {
    height: "100%",
    background: "var(--gradient, linear-gradient(90deg, #4a9eff, #00d4ff))",
    borderRadius: 4,
    transition: "width 0.3s ease",
  },
  // An incomplete stage without a measurable fraction uses a fixed-width stripe.
  barIndeterminate: {
    position: "absolute",
    left: "30%",
    width: "40%",
    top: 0,
    bottom: 0,
    height: "100%",
    background: "var(--gradient, linear-gradient(90deg, #4a9eff, #00d4ff))",
    borderRadius: 4,
  },
  pctText: {
    color: "var(--accent-text, #4a9eff)",
    fontSize: 20,
    fontWeight: 700,
    marginTop: 8,
  },
};

// ─── In-app Debug HUD ────────────────────────────────────────────
/// Shows the last paint/pick operation detail as a small monospace line. This
/// replaces the F12 console (unavailable in Tauri release builds) so the user
/// can verify, without devtools, that painting lands on the face under the
/// cursor (iteration 14). The box itself stays pointer-transparent so it never
/// blocks viewport input; only the collapse/expand affordance is clickable
/// (child pointer-events:auto overrides the box's none). Collapsed state is
/// component-local: fresh diagnostics still arrive but stay folded until the
/// user expands again.
function DebugHud() {
  const t = useT();
  const debug = useAppStore((s) => s.lastPaintDebug);
  const probe = useAppStore((s) => s.hoverProbe);
  const [collapsed, setCollapsed] = useState(false);
  if (!debug && !probe) return null;
  if (collapsed) {
    return (
      <button
        onClick={() => setCollapsed(false)}
        style={debugStyles.icon}
        title={t("debugHud.expand")}
      >
        ⓘ
      </button>
    );
  }
  return (
    <div style={debugStyles.box}>
      <button
        onClick={() => setCollapsed(true)}
        style={debugStyles.collapseBtn}
        title={t("debugHud.collapse")}
      >
        –
      </button>
      {probe && <div style={debugStyles.probe}>{probe}</div>}
      {debug && <div>{debug}</div>}
    </div>
  );
}

const debugStyles: Record<string, React.CSSProperties> = {
  box: {
    position: "absolute",
    bottom: 32,
    left: 12,
    background: "var(--debug-bg, rgba(20,24,28,0.85))",
    color: "var(--success, #9fe7a0)",
    border: "1px solid var(--success-border, #2e7d32)",
    borderRadius: 6,
    padding: "4px 24px 4px 8px",
    fontSize: 11,
    fontFamily: "ui-monospace, Menlo, Consolas, monospace",
    zIndex: 6,
    pointerEvents: "none",
    maxWidth: 520,
    whiteSpace: "pre-wrap",
    wordBreak: "break-all",
  },
  probe: {
    color: "var(--debug-probe, #ffd479)",
    borderBottom: "1px dashed rgba(255,212,121,0.4)",
    paddingBottom: 2,
    marginBottom: 2,
  },
  collapseBtn: {
    position: "absolute",
    top: 2,
    right: 2,
    width: 18,
    height: 18,
    lineHeight: "18px",
    padding: 0,
    border: "none",
    borderRadius: 4,
    background: "transparent",
    color: "inherit",
    cursor: "pointer",
    fontSize: 12,
    // The parent box is pointer-transparent; re-enable hits for the button
    // alone so the diagnostics text still never blocks viewport input.
    pointerEvents: "auto",
  },
  icon: {
    position: "absolute",
    bottom: 32,
    left: 12,
    width: 24,
    height: 24,
    padding: 0,
    border: "1px solid var(--success-border, #2e7d32)",
    borderRadius: 6,
    background: "var(--debug-bg, rgba(20,24,28,0.85))",
    color: "var(--success, #9fe7a0)",
    cursor: "pointer",
    fontSize: 13,
    zIndex: 6,
  },
};

// ─── Segment View Hint ─────────────────────────────────────────────
/// One-shot info card (top-centre, non-blocking): raised by the auto-fuse
/// when a partition lands while the user is in paint view. Two explicit
/// choices — jump to the segment view or stay — because silently flipping
/// the render mode under a mid-paint user would be worse than the trip.
/// Hidden once the suggestion is honored (segmentView flips on) or dismissed.
function SegmentViewHint() {
  const t = useT();
  const isLoaded = useAppStore((s) => s.isLoaded);
  const segmentView = useAppStore((s) => s.segmentView);
  const hint = useAppStore((s) => s.segmentViewHint);

  if (!isLoaded || !hint || segmentView) return null;

  return (
    <div style={segHintStyles.wrap}>
      <div style={segHintStyles.card} role="status">
        <span>{t("view.segmentHint")}</span>
        <button
          className="cym-btn"
          style={segHintStyles.primary}
          onClick={() => useAppStore.getState().setSegmentView(true)}
        >
          {t("view.segmentHintSwitch")}
        </button>
        <button
          className="cym-btn"
          style={segHintStyles.secondary}
          onClick={() => useAppStore.getState().dismissSegmentViewHint()}
        >
          {t("view.segmentHintStay")}
        </button>
      </div>
    </div>
  );
}

const segHintStyles: Record<string, React.CSSProperties> = {
  wrap: {
    position: "absolute",
    bottom: 16,
    width: "max-content",
    maxWidth: "calc(100% - 32px)",
    left: "50%",
    transform: "translateX(-50%)",
    zIndex: 20,
    // The strip itself must never eat viewport clicks — only the card does.
    pointerEvents: "none",
  },
  card: {
    display: "flex",
    alignItems: "center",
    gap: 10,
    padding: "8px 12px",
    background: "var(--toast-bg, rgba(34,40,48,0.95))",
    border: "1px solid var(--accent, #4a9eff)",
    borderRadius: 8,
    color: "var(--text-1, #eee)",
    fontSize: 12.5,
    pointerEvents: "auto",
    boxShadow: "0 6px 24px var(--shadow, rgba(0,0,0,0.3))",
  },
  primary: {
    padding: "4px 10px",
    border: "1px solid var(--accent-border, #2b6cb0)",
    background: "var(--accent, #3a5a7a)",
    color: "var(--on-accent, #fff)",
    borderRadius: 6,
    cursor: "pointer",
    fontSize: 12,
    fontWeight: 600,
    whiteSpace: "nowrap",
  },
  secondary: {
    padding: "4px 10px",
    border: "1px solid var(--border, #555)",
    background: "transparent",
    color: "var(--text-2, #aaa)",
    borderRadius: 6,
    cursor: "pointer",
    fontSize: 12,
    whiteSpace: "nowrap",
  },
};

// ─── Transient Toast ──────────────────────────────────────────────
/// Shows a short-lived popup (e.g. "添加分区成功") and auto-dismisses.
function Toast() {
  const toast = useAppStore((s) => s.toast);
  const setToast = useAppStore((s) => s.setToast);
  useEffect(() => {
    if (!toast) return;
    const id = setTimeout(() => setToast(null), 2500);
    return () => clearTimeout(id);
  }, [toast, setToast]);
  if (!toast) return null;
  return (
    <div style={toastStyles.box}>
      <span style={toastStyles.icon}>ℹ️</span>
      <span style={toastStyles.text}>{toast}</span>
    </div>
  );
}

const toastStyles: Record<string, React.CSSProperties> = {
  box: {
    position: "absolute",
    top: 56,
    left: "50%",
    transform: "translateX(-50%)",
    background: "var(--toast-bg, rgba(34,40,48,0.95))",
    color: "var(--toast-text, #e8f0ff)",
    border: "1px solid var(--accent, #4a9eff)",
    borderRadius: 8,
    padding: "10px 18px",
    fontSize: 14,
    display: "flex",
    alignItems: "center",
    gap: 8,
    zIndex: 20,
    boxShadow: "0 6px 24px var(--shadow, rgba(0,0,0,0.3))",
    pointerEvents: "none",
  },
  icon: { fontSize: 16 },
  text: { fontWeight: 600 },
};

// ─── Viewport Root ────────────────────────────────────────────────
export function Viewport({ onImport, onExample }: { onImport?: () => void; onExample?: () => void } = {}) {
  const tabEpoch = useAppStore(s => s.tabEpoch);
  const busy = useAppStore(s => s.importBusy || s.isLoading || s.saveBusy);
  const showDiagnostics = useAppStore(s => s.showViewportDiagnostics);
  const quality = useAppStore(s => s.renderQuality);
  const isLoaded = useAppStore((s) => s.isLoaded);

  return (
    <div style={{ width: "100%", height: "100%", position: "relative" }}>
      {isLoaded && <Canvas
        frameloop="demand"
        dpr={quality === "economy" ? 1 : quality === "high" ? 2 : [1.25, 1.5]}
        orthographic
        camera={{ position: [50, 50, 50], zoom: 1 }}
        gl={{ antialias: true }}
        className="model-canvas"
        onCreated={({ gl }) => {
          log.info("Viewport", "Canvas ready", {
            pixelRatio: gl.getPixelRatio(),
            size: [gl.domElement.width, gl.domElement.height],
          });
        }}
      >
        <SceneSetup />

        <CameraFit />
        <ControlsBridge />
        {isLoaded && <MeshDisplay key={tabEpoch} />}
        <AdaptiveGrid />
        {isLoaded && <ViewGizmo />}
      </Canvas>}
      <ProgressBar />
      {isLoaded && <ViewportDisplay key={tabEpoch} />}
      <PartitionEntry />
      <SegmentViewHint />
      <MergeBar />
      {showDiagnostics && <DebugHud />}
      <Toast />
      {!isLoaded && !busy && <Welcome onImport={onImport} onExample={onExample} />}
    </div>
  );
}
