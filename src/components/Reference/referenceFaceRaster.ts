import * as T from "three";
import type { SemanticReliefRaster } from "./semanticReliefGeometry";

/** Read the first rendered triangle at each sample in the locked camera. */
export function readReferenceFaceRaster(
  renderer: T.WebGLRenderer,
  geometry: T.BufferGeometry,
  faceIds: readonly number[],
  camera: T.OrthographicCamera,
  width: number,
  height: number,
): SemanticReliefRaster {
  // RGB stores a one-based render triangle ID. Zero is the background.
  if (faceIds.length >= 0xffffff) throw Error("This view has too many triangles for relief analysis.");
  const material = new T.ShaderMaterial({
    glslVersion: T.GLSL3,
    side: T.DoubleSide,
    blending: T.NoBlending,
    vertexShader: `
      flat out uint triangleId;
      void main() {
        triangleId = uint(gl_VertexID / 3 + 1);
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: `
      flat in uint triangleId;
      out vec4 packedId;
      void main() {
        uvec3 bytes = uvec3(triangleId, triangleId >> 8u, triangleId >> 16u) & uvec3(255u);
        packedId = vec4(vec3(bytes) / 255.0, 1.0);
      }
    `,
  });
  const scene = new T.Scene();
  scene.background = new T.Color(0);
  scene.add(new T.Mesh(geometry, material));
  const renderTarget = new T.WebGLRenderTarget(width, height, {
    minFilter: T.NearestFilter,
    magFilter: T.NearestFilter,
  });
  const previous = renderer.getRenderTarget();
  const rgba = new Uint8Array(width * height * 4);
  try {
    renderer.setRenderTarget(renderTarget);
    renderer.render(scene, camera);
    renderer.readRenderTargetPixels(renderTarget, 0, 0, width, height, rgba);
  } finally {
    renderer.setRenderTarget(previous);
    renderTarget.dispose();
    material.dispose();
  }

  const firstHit = new Int32Array(width * height).fill(-1);
  for (let row = 0; row < height; row++) {
    for (let x = 0; x < width; x++) {
      const byte = ((height - row - 1) * width + x) * 4;
      const triangle = rgba[byte] + 256 * rgba[byte + 1] + 65536 * rgba[byte + 2];
      if (triangle && triangle <= faceIds.length) firstHit[row * width + x] = faceIds[triangle - 1];
    }
  }
  const towardCamera = camera.getWorldDirection(new T.Vector3()).negate().toArray();
  return { width, height, firstHit, towardCamera };
}

/** Refine a small region at twice the locked sampling density without changing its view. */
export function refinedReferenceCamera(
  camera: T.OrthographicCamera,
  width: number,
  height: number,
  [left, top, right, bottom]: readonly [number, number, number, number],
) {
  const fullWidth = 2 * width, fullHeight = 2 * height;
  const margin = 8; // Four base samples around the candidate preserve the lip.
  const x0 = Math.max(0, Math.floor(left * fullWidth) - margin);
  const y0 = Math.max(0, Math.floor(top * fullHeight) - margin);
  const x1 = Math.min(fullWidth, Math.ceil(right * fullWidth) + margin);
  const y1 = Math.min(fullHeight, Math.ceil(bottom * fullHeight) + margin);
  const cropped = camera.clone();
  cropped.setViewOffset(fullWidth, fullHeight, x0, y0, x1 - x0, y1 - y0);
  cropped.updateMatrixWorld();
  return { camera: cropped, width: x1 - x0, height: y1 - y0 };
}
