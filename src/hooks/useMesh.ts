import { optimizedViewport } from "../utils/performanceMode";
import { expandShell } from "../components/Viewport/renderShell";
import { brushBuffers, faceCapacity, uploadAll, uploadFaces } from "../components/Viewport/brushBuffers";
import { useCallback, useLayoutEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { useAppStore } from "../store/appStore";
import { log } from "../utils/logger";

/**
 * Hook for managing mesh geometry and Three.js BufferGeometry
 */
export function useMesh(invalidate: () => void) {
  const meshData = useAppStore((s) => s.meshData);
  const geometryRef = useRef<THREE.BufferGeometry | null>(null);
  const nonIndexedRef = useRef<THREE.BufferGeometry | null>(null);

  // Base geometry: position + index. Depends ONLY on meshData, so
  // toggling the segment/paint view or selecting a region never reallocates
  // buffers or recomputes normals (the previous source of view-switch lag).
  const baseGeometry = useMemo(() => {
    if (!meshData) {
      log.debug("useMesh", "buildBaseGeometry: no meshData");
      return null;
    }
    const cached = brushBuffers.get(meshData.faces);
    if (cached && cached.geometry === nonIndexedRef.current) return cached.base;
    log.info("useMesh", "buildBaseGeometry", {
      vertices: meshData.vertices.length / 3,
      faces: meshData.faces.length / 3,
    });
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute(
      "position",
      new THREE.BufferAttribute(meshData.vertices instanceof Float32Array ? meshData.vertices : new Float32Array(meshData.vertices), 3)
    );
    geometry.setIndex(new THREE.BufferAttribute(meshData.faces instanceof Uint32Array ? meshData.faces : new Uint32Array(meshData.faces), 1));
    geometry.computeBoundingSphere();
    // NOTE: `geometryRef` is deliberately NOT written here. It is contracted to
    // hold the geometry that is actually RENDERED — the non-indexed expansion
    // built in `buildGeometry` — and `updateFaceColors` bails out on anything
    // without a `color` attribute, which this indexed base geometry never has.
    // Writing it from a useMemo was also a render-phase side effect (P1-8).
    return geometry;
    // Deps are the STABLE sub-references (vertices/faces/bbox), NOT the whole
    // `meshData` object. `updateSegmentLabels` spreads `meshData` (keeping these
    // array refs) and only swaps `segmentLabels`/`faceColors`, so a label update
    // no longer triggers a full geometry rebuild + normal recompute — the
    // dominant cause of the "添加分区出现得较晚" lag (iteration 9, problem 2).
  }, [meshData?.vertices, meshData?.faces, meshData?.bbox]);

  useLayoutEffect(() => {
    const geometry = nonIndexedRef.current;
    if (meshData && baseGeometry && geometry) {
      brushBuffers.set(meshData.faces, { base: baseGeometry, geometry, colors: meshData.faceColors });
      invalidate();
    }
  }, [meshData, baseGeometry, invalidate]);

  // Per-face colors. The rendered geometry is NON-INDEXED: each face owns its
  // own 3 consecutive vertices, so the per-vertex color attribute laid out as
  // `[f0v0,f0v1,f0v2, f1v0,...]` (which `updateFaceColors` and the precomputed
  // color arrays use) maps 1:1 to `faceIdx*3+v`. With an INDEXED geometry the
  // position buffer holds shared vertices, so `faceIdx*3+v` landed on unrelated
  // shared vertices and painted entirely the wrong faces ("ring at hand, red at
  // the arm", iteration 14). `expandShell` expands the indexed
  // buffer into this flat layout while keeping the SAME triangle/face order, so
  // the raycaster's `faceIndex` still equals the backend face index.
  const buildGeometry = useCallback((): THREE.BufferGeometry | null => {
    if (!baseGeometry || !meshData) {
      log.debug("useMesh", "buildGeometry: no base geometry");
      return null;
    }
    const faceCount = meshData.faceCount;

    // Rebuild the non-indexed shell only when the underlying base geometry
    // changes (mesh reload or a brush stroke exceeding the reserve).
    if (!nonIndexedRef.current || nonIndexedRef.current.userData.baseId !== baseGeometry.uuid) {
      if (nonIndexedRef.current) nonIndexedRef.current.dispose();
      const g = expandShell(baseGeometry, faceCapacity(faceCount), optimizedViewport);
      g.userData.baseId = baseGeometry.uuid;
      nonIndexedRef.current = g;
    }
    const geometry = nonIndexedRef.current;
    const capacity = geometry.getAttribute("position").count;

    // Keep paint in one normalized byte buffer. Segment view is a shader
    // uniform change, so selecting a label never rebuilds either colour set.
    let colorAttr = geometry.getAttribute("color") as THREE.BufferAttribute | undefined;
    if (!colorAttr) {
      colorAttr = new THREE.BufferAttribute(new Uint8Array(capacity * 3), 3, true);
      geometry.setAttribute("color", colorAttr);
    }
    const src = meshData.faceColors;
    if (geometry.userData.colorSource !== src) {
      const dst = colorAttr.array;
      for (let i = 0; i < faceCount; i++) {
        const k = i * 4;
        for (let j = i * 9; j < i * 9 + 9; j += 3) {
          dst[j] = src[k];
          dst[j + 1] = src[k + 1];
          dst[j + 2] = src[k + 2];
        }
      }
      geometry.userData.colorSource = src;
      uploadAll(colorAttr);
    }

    // Per-vertex segment label for the shader-based hover/selection highlight
    // (option B). The rendered geometry is non-indexed: face f owns vertices
    // 3f, 3f+1, 3f+2, so all three share `segmentLabels[f]`. Rebuilt only when
    // the labels array identity changes (auto-segment / manual partition), NOT
    // on every view toggle, keeping the O(F) write off the interactive hot
    // path. The sentinel -2 means "no segment" and never matches the shader's
    // `uHighlightLabel` (which is -1 when nothing is highlighted).
    const labels = meshData.segmentLabels;
    const hasLabels = !!labels && labels.length === faceCount;
    let segLabelAttr = geometry.getAttribute("aSegLabel") as THREE.Float32BufferAttribute | undefined;
    if (!segLabelAttr || segLabelAttr.count < faceCount * 3) {
      segLabelAttr = new THREE.BufferAttribute(new Float32Array(capacity), 1);
      geometry.setAttribute("aSegLabel", segLabelAttr);
    }
    if (geometry.userData.segLabelId !== labels) {
      const labArr = segLabelAttr.array as Float32Array;
      for (let f = 0; f < faceCount; f++) {
        const lab = hasLabels ? labels[f] : -2;
        labArr[f * 3] = lab;
        labArr[f * 3 + 1] = lab;
        labArr[f * 3 + 2] = lab;
      }
      uploadAll(segLabelAttr);
      geometry.userData.segLabelId = labels;
    }
    // Issue #24: per-face hidden flag (0/1), consumed by the segment shader's
    // discard. Values are (re)written by the Viewport visibility effect —
    // this only guarantees the attribute exists with the right count.
    let hiddenAttr = geometry.getAttribute("aHidden") as THREE.BufferAttribute | undefined;
    if (!hiddenAttr || hiddenAttr.count < faceCount * 3) {
      hiddenAttr = new THREE.BufferAttribute(new Int8Array(capacity), 1);
      geometry.setAttribute("aHidden", hiddenAttr);
    }

    // NOTE (P1-8): deliberately does NOT publish `geometryRef` here. Callers
    // invoke `buildGeometry` from a render-phase `useMemo`, so writing the ref
    // here would still be a render-phase side effect — one indirection deeper
    // than the two removed in 550289e, and therefore easy to miss. The caller
    // publishes via `publishGeometry` in a layout effect instead.
    return geometry;
  }, [baseGeometry, meshData]);

  // A layout effect closes the window before the browser can
  // dispatch a pointer event, so `updateFaceColors` can never observe a
  // geometry that was rendered but never committed.
  const publishGeometry = useCallback((geometry: THREE.BufferGeometry | null) => {
    geometryRef.current = geometry;
  }, []);

  const updateFaceColors = useCallback(
    (updatedFaces: number[], updatedColors: number[][]) => {
      if (!geometryRef.current) {
        log.warn("useMesh", "updateFaceColors: no geometry ref");
        return;
      }

      const colorAttr = geometryRef.current.getAttribute("color") as THREE.BufferAttribute;
      if (!colorAttr) return;

      log.debug("useMesh", "updateFaceColors", { count: updatedFaces.length });


      for (let j = 0; j < updatedFaces.length; j++) {
        const faceIdx = updatedFaces[j];
        const c = updatedColors[j];
        for (let v = 0; v < 3; v++) {
          const k = faceIdx * 9 + v * 3;
          colorAttr.array[k] = c[0];
          colorAttr.array[k+1] = c[1];
          colorAttr.array[k+2] = c[2];
        }
      }

      // Write back to the store's canonical faceColors so undo snapshots,
      // redo and `finalizeSegment` all see the CURRENT paint state. In-place
      // mutation keeps the `meshData` reference stable (no camera reset, no
      // geometry rebuild) — iteration 18, B2/B3.
      useAppStore.getState().applyFaceColors(updatedFaces, updatedColors);

      uploadFaces(colorAttr, updatedFaces, 9);
      invalidate();

      // Iteration 28 diagnostic: read back the GPU buffer at the FIRST updated
      // face to confirm the write actually landed. Pure black on screen with a
      // non-black readback would mean the data is correct but something in the
      // render/tonemapping path hides it; a black readback means the color
      // source itself was ~0 (i.e. currentColor was black). This is the only
      // information that can disambiguate the two without devtools.
      if (updatedFaces.length > 0) {
        const f0 = updatedFaces[0];
        const r0 = colorAttr.getX(f0 * 3);
        const g0 = colorAttr.getY(f0 * 3);
        const b0 = colorAttr.getZ(f0 * 3);
        return `#${Math.round(r0 * 255).toString(16).padStart(2, "0")}${Math.round(g0 * 255).toString(16).padStart(2, "0")}${Math.round(b0 * 255).toString(16).padStart(2, "0")}`.toUpperCase();
      }
      return null;
    },
    [invalidate]
  );

  // Undo, gradient and region fill arrive as packed RGBA. Avoid allocating one JS array per face.
  const applyPackedColors = useCallback((ids: ArrayLike<number> & Iterable<number>, rgba: ArrayLike<number>) => {
    const attr = geometryRef.current?.getAttribute("color") as THREE.BufferAttribute | undefined;
    const mirror = useAppStore.getState().meshData?.faceColors;
    if (!attr || !mirror) return;
    const rgb = attr.array;
    for (let i = 0; i < ids.length; ++i) {
      const face = ids[i], offset = face*4, p = i*4;
      mirror[offset] = rgba[p]; mirror[offset+1] = rgba[p+1];
      mirror[offset+2] = rgba[p+2]; mirror[offset+3] = rgba[p+3];
      for (let j = face*9; j < face*9+9; j+=3) {
        rgb[j] = rgba[p]; rgb[j+1] = rgba[p+1]; rgb[j+2] = rgba[p+2];
      }
    }
    useAppStore.setState({ paintDirty:true });
    uploadFaces(attr, ids, 9);
    invalidate();
  }, [invalidate]);

  return { buildGeometry, publishGeometry, updateFaceColors, applyPackedColors, geometryRef };
}
