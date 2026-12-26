import { SEGMENT_COLORS_RGB, SEGMENT_PALETTE_SIZE } from "../../utils/segmentPalette";
import { useFrame, useThree } from "@react-three/fiber";
import { useCallback, useLayoutEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { DEFAULT_FACE_COLOR_RGBA } from "../../utils/replaceColour";

interface Preview {
  label: number | null;
  color: number | string | number[];
  opacity: number;
  segmentView: boolean;
  selectedSegment: number | null;
}

/** Display-only colour, visibility and confirmation effects. No changes to
 * the mesh attributes, so swatch previews never enter history or exports. */
export function useSurfaceEffects({ label, color, opacity, segmentView, selectedSegment }: Preview) {
  const invalidate = useThree(s => s.invalidate);
  const start = useRef(0);
  const uniforms = useMemo(() => ({
    uSegmentView: { value: false },
    uSelectedSegment: { value: -1 },
    uPalette: { value: SEGMENT_COLORS_RGB.map(rgb => new THREE.Vector3(...rgb)) },
    uHighlightLabel: { value: -1 },
    uHighlightColor: { value: new THREE.Color() },
    uHighlightOpacity: { value: 0 },
    uConfirmationLabel: { value: -1 },
    uOrigin: { value: new THREE.Vector3() },
    uRadius: { value: 1 },
    uTime: { value: 1 },
    uSoft: { value: false },
    uBlank: { value: DEFAULT_FACE_COLOR_RGBA[0] / 255 },
  }), []);

  useLayoutEffect(() => {
    uniforms.uSegmentView.value = segmentView;
    uniforms.uSelectedSegment.value = selectedSegment ?? -1;
    uniforms.uHighlightLabel.value = label ?? -1;
    uniforms.uHighlightOpacity.value = opacity;
    const tint = uniforms.uHighlightColor.value;
    if (Array.isArray(color)) tint.setRGB(color[0] / 255, color[1] / 255, color[2] / 255, THREE.SRGBColorSpace);
    else tint.set(color);
    invalidate();
  }, [label, color, opacity, segmentView, selectedSegment, uniforms, invalidate]);

  const confirm = useCallback((target: number | null, origin?: THREE.Vector3, radius?: number) => {
    const mode = document.documentElement.dataset.motion;
    uniforms.uConfirmationLabel.value = target == null || mode === "off" ? -1 : target;
    uniforms.uSoft.value = mode !== "full" || !origin;
    if (origin) uniforms.uOrigin.value.copy(origin);
    uniforms.uRadius.value = Math.max(.001, radius ?? 1);
    start.current = performance.now();
    invalidate();
  }, [uniforms, invalidate]);

  useFrame(() => {
    if (uniforms.uConfirmationLabel.value < 0) return;
    const elapsed = performance.now() - start.current;
    uniforms.uTime.value = elapsed / (uniforms.uSoft.value ? 120 : 320);
    if (uniforms.uTime.value >= 1 || document.documentElement.dataset.motion === "off") {
      uniforms.uConfirmationLabel.value = -1;
    } else invalidate();
  });

  return {
    confirm,
    assignHighlightMaterial: useCallback((material: THREE.Material | null) => {
      if (!material) return;
      material.onBeforeCompile = shader => {
        Object.assign(shader.uniforms, uniforms);
        shader.vertexShader = shader.vertexShader
          .replace("#include <common>", `#include <common>
            attribute float aSegLabel, aHidden;
            flat varying float vSegLabel, vHidden;
            varying vec3 vLocal;
            varying float vFacing;`)
          .replace("#include <begin_vertex>", `#include <begin_vertex>
            vSegLabel = aSegLabel; vHidden = aHidden; vLocal = position;
            vFacing = abs((normalMatrix * normal).z);`);
        // useMesh stores normalized sRGB bytes. Decode once before lighting.
        // Studio shows the editor's default grey as neutral white clay.
        shader.fragmentShader = shader.fragmentShader
          .replace("#include <common>", `#include <common>
            uniform bool uSegmentView;
            uniform float uSelectedSegment;
            uniform vec3 uPalette[${SEGMENT_PALETTE_SIZE}];
            uniform float uHighlightLabel, uHighlightOpacity, uBlank;
            uniform vec3 uHighlightColor;
            uniform float uConfirmationLabel, uRadius, uTime;
            uniform bool uSoft;
            uniform vec3 uOrigin;
            flat varying float vSegLabel, vHidden;
            varying vec3 vLocal;
            varying float vFacing;`)
          .replace("#include <color_fragment>", `#include <color_fragment>
            if (vHidden > .5) discard;
            if (uSegmentView && vSegLabel >= 0.) {
              vec3 rgb = uPalette[int(vSegLabel) % ${SEGMENT_PALETTE_SIZE}];
              if (uSelectedSegment >= 0.) {
                rgb = abs(uSelectedSegment - vSegLabel) < .5
                  ? min(rgb + vec3(60.), vec3(255.)) : floor(rgb * .4);
              }
              diffuseColor.rgb = rgb / 255.;
            }
            #ifdef PHONG
              if (all(lessThan(abs(diffuseColor.rgb - vec3(uBlank)), vec3(.001))))
                diffuseColor.rgb = vec3(.86, .875, .90);
            #endif
            diffuseColor = sRGBTransferEOTF(diffuseColor);
            if (vHidden < -.5) {
              float rim = 1. - smoothstep(.03, .37, vFacing);
              diffuseColor.rgb = mix(diffuseColor.rgb, vec3(.05,.39,.85), .08 + rim * .48);
            }
            if (uHighlightLabel >= 0. && abs(vSegLabel - uHighlightLabel) < .5)
              diffuseColor.rgb = mix(diffuseColor.rgb, uHighlightColor, uHighlightOpacity);
            if (uConfirmationLabel >= 0. && abs(vSegLabel - uConfirmationLabel) < .5) {
              float d = distance(vLocal, uOrigin) / uRadius;
              float wave = uSoft ? .08 : .21 * (1. - smoothstep(0., .12, abs(d - 1.35 * uTime)));
              diffuseColor.rgb = mix(diffuseColor.rgb, vec3(1.), wave * (1. - uTime));
            }`);
      };
      material.needsUpdate = true;
    }, [uniforms]),
  };
}
