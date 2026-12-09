import type { Point } from "./referenceGeometry";
import type { VerifyCavitySource } from "./semanticReliefCavityPhoto";

type FittedTriangle = { x: number; y: number; width: number; score: number };

const MAX_SAMPLE_SIZE = 512;
const SAMPLE_COUNT = 11;
const MIN_SIDE_CONTRAST = 14;

function findInvertedTriangleFit(image: ImageData, [u, v]: Point, shaded = true): FittedTriangle | null {
  const { width, height, data } = image;
  if (Math.min(width, height) < 120 || ![u, v].every(value => value >= 0 && value <= 1)) return null;
  const midX = u * (width - 1), midY = v * (height - 1);
  const startX = Math.max(0, Math.round(midX - .055 * width));
  const endX = Math.min(width - 1, Math.round(midX + .055 * width));
  const startY = Math.max(0, Math.round(midY - .055 * height));
  const endY = Math.min(height - 1, Math.round(midY + .040 * height));
  const luma = new Float32Array(width * height);
  for (let i = 0; i < luma.length; i++) {
    const p = i * 4;
    luma[i] = .2126 * data[p] + .7152 * data[p + 1] + .0722 * data[p + 2];
  }
  function sample(x: number, y: number) {
    const left = Math.floor(x), top = Math.floor(y);
    const u = x - left, v = y - top;
    const start = top * width + left;
    return (1 - v) * ((1 - u) * luma[start] + u * luma[start + 1]) +
      v * ((1 - u) * luma[start + width] + u * luma[start + width + 1]);
  }
  const dark = new Float32Array(SAMPLE_COUNT);
  const light = new Float32Array(SAMPLE_COUNT);
  const insideLight = new Float32Array(SAMPLE_COUNT);
  const outsideLight = new Float32Array(SAMPLE_COUNT);
  const middleSample = Math.floor(SAMPLE_COUNT / 2);
  function edge(ax: number, ay: number, bx: number, by: number, radius: number, base: boolean) {
    const dx = bx - ax, dy = by - ay;
    const length = Math.hypot(dx, dy);
    const nx = -dy / length, ny = dx / length;
    for (let i = 0; i < SAMPLE_COUNT; i++) {
      const fraction = .18 + .64 * i / (SAMPLE_COUNT - 1);
      const x = ax + fraction * dx, y = ay + fraction * dy;
      const a = sample(x - radius * nx, y - radius * ny);
      const b = sample(x + radius * nx, y + radius * ny);
      const middle = sample(x, y);
      const before = sample(x - nx, y - ny);
      const after = sample(x + nx, y + ny);
      dark[i] = Math.min(a, b) - Math.min(middle, before, after);
      if (base) light[i] = Math.max(middle, before, after) - Math.max(a, b);
      else if (shaded) {
        insideLight[i] = a - sample(x - 2.5 * radius * nx, y - 2.5 * radius * ny);
        outsideLight[i] = b - sample(x + 2.5 * radius * nx, y + 2.5 * radius * ny);
      }
    }
    const shadow = dark.sort()[middleSample];
    if (base) return Math.max(shadow, light.sort()[middleSample]);
    if (!shaded || shadow < MIN_SIDE_CONTRAST) return shadow;
    // A recessed diagonal has a continuous light shoulder on one side of its dark center.
    const shoulder = Math.max(insideLight.sort()[middleSample], outsideLight.sort()[middleSample]);
    return Math.min(shadow, 4 * shoulder);
  }
  let best: FittedTriangle | null = null;
  const alternatives: FittedTriangle[] = [];
  // The small molded marking has two dark diagonals. Its top lip can be a shadow or a highlight.
  for (const ratio of [.038, .05, .062, .074, .086]) {
    const scale = ratio * Math.min(width, height);
    const radius = Math.max(2, Math.min(4, .126 * scale));
    const margin = 2.5 * radius;
    for (const aspect of [.57, .72, .88, 1.04]) for (const slope of [-.26, -.13, 0, .13, .26]) {
      for (let x = startX; x <= endX; x += 2) {
        const left = x - .5 * scale, right = x + .5 * scale;
        if (left < margin || right >= width - margin - 1) continue;
        for (let y = startY; y <= endY; y += 2) {
          const a = y - scale * (aspect / 3 + slope / 2);
          const b = y - scale * (aspect / 3 - slope / 2);
          const c = y + scale * aspect * 2 / 3;
          if (Math.min(a, b) < margin || c >= height - margin - 1) continue;
          const top = 2 * edge(left, a, right, b, radius, true);
          if (top < MIN_SIDE_CONTRAST) continue;
          for (const lean of [-.15, 0, .15]) {
            const tip = x + lean * scale;
            const rightEdge = edge(right, b, tip, c, radius, false);
            if (rightEdge < MIN_SIDE_CONTRAST) continue;
            const score = Math.min(top, rightEdge, edge(tip, c, left, a, radius, false));
            if (score < MIN_SIDE_CONTRAST) continue;
            const fit = { x, y, width: scale, score };
            alternatives.push(fit);
            if (!best || score > best.score) best = fit;
          }
        }
      }
    }
  }
  if (!best) return null;
  const { x, y, width: span, score } = best;
  return alternatives.some(other => other.score >= .8 * score && Math.hypot(x - other.x, y - other.y) > .9 * span)
    ? null : best;
}

export function findInvertedTriangle(image: ImageData, hint: Point): Point | null {
  const fitted = findInvertedTriangleFit(image, hint);
  return fitted ? [fitted.x / (image.width - 1), fitted.y / (image.height - 1)] : null;
}

function trianglePhotoProof(image: ImageData, fitted: FittedTriangle) {
  const { width, height } = image;
  const { x, y } = fitted;
  // Include the entire fitted feature and a strip of its surrounding material.
  const halfWidth = Math.round(Math.max(.039 * height, .65 * fitted.width));
  const halfHeight = Math.round(Math.max(.0312 * height, .62 * fitted.width));
  const packed = new Uint8Array(Math.ceil(width * height / 8));
  for (let row = Math.max(0, y - halfHeight); row <= Math.min(height - 1, y + halfHeight); row++) {
    for (let column = Math.max(0, x - halfWidth); column <= Math.min(width - 1, x + halfWidth); column++) {
      const index = row * width + column;
      packed[index >> 3] |= 1 << (index & 7);
    }
  }
  let data = "";
  for (const byte of packed) data += String.fromCharCode(byte);
  return { size: [width, height] as Point, mask: btoa(data), point: [x / (width - 1), y / (height - 1)] as Point };
}

export async function findInvertedTrianglePhotoEvidence(
  dataUrl: string, hints: readonly Point[], verify?: VerifyCavitySource,
): Promise<Point | null> {
  const image = new Image();
  image.src = dataUrl;
  try {
    await image.decode();
    const surface = document.createElement("canvas");
    const shrink = Math.min(1, MAX_SAMPLE_SIZE / Math.max(image.naturalWidth, image.naturalHeight));
    surface.width = Math.round(image.naturalWidth * shrink);
    surface.height = Math.round(image.naturalHeight * shrink);
    const context = surface.getContext("2d", { willReadFrequently: true });
    if (!context) return null;
    context.drawImage(image, 0, 0, surface.width, surface.height);
    const pixels = context.getImageData(0, 0, surface.width, surface.height);
    for (const hint of hints) {
      const fitted = findInvertedTriangleFit(pixels, hint);
      if (!fitted) continue;
      if (!verify) return [fitted.x / (pixels.width - 1), fitted.y / (pixels.height - 1)];
      const proof = trianglePhotoProof(pixels, fitted);
      return await verify(dataUrl, proof) ? proof.point : null;
    }
    if (verify) for (const hint of hints) {
      // Compression and angle can suppress the small highlights. Still require all three edges and
      // verify the whole thumbnail neighborhood against the independently archived source image.
      const fitted = findInvertedTriangleFit(pixels, hint, false);
      if (fitted) {
        const proof = trianglePhotoProof(pixels, fitted);
        if (await verify(dataUrl, proof)) return proof.point;
      }
    }
    return null;
  } catch {
    return null;
  }
}
