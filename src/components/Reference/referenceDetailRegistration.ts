export interface DetailMask {
  width: number;
  height: number;
  /** One value per image pixel, in row order. Nonzero values are inside. */
  pixels: Uint8Array;
}

export type DetailPoint = readonly [number, number];

/** Half-open bounds in the mask's pixel coordinates. */
export type DetailMaskBounds = readonly [left: number, top: number, right: number, bottom: number];

type Warp = [
  horizontalScale: number, horizontalShear: number, horizontalOffset: number,
  verticalShear: number, verticalScale: number, verticalOffset: number,
  horizontalPerspective: number, verticalPerspective: number,
];

/** A worker-safe fit of full-image coordinates, with per-image bounds to reverse normalization. */
export interface DetailFit {
  silhouetteIoU: number;
  initialSilhouetteIoU: number;
  sourceBounds: DetailMaskBounds;
  targetBounds: DetailMaskBounds;
  sourceSize: DetailPoint;
  targetSize: DetailPoint;
  targetToSourceWarp: Warp;
}

const GRID_WIDTH = 96;
const GRID_HEIGHT = 60;
// Score a margin so that moving a silhouette outside its original bounds still incurs error.
const GRID_EXTENT = 1.22;

function validMask(mask: DetailMask): boolean {
  return Number.isSafeInteger(mask.width) && Number.isSafeInteger(mask.height) &&
    mask.width > 0 && mask.height > 0 && mask.pixels.length === mask.width * mask.height;
}

export function detailMaskBounds(mask: DetailMask): DetailMaskBounds | null {
  if (!validMask(mask)) return null;
  const { width, height, pixels } = mask;
  let left = width;
  let top = height;
  let right = 0;
  let bottom = 0;
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      if (pixels[y * width + x] === 0) continue;
      left = Math.min(left, x);
      top = Math.min(top, y);
      right = Math.max(right, x + 1);
      bottom = Math.max(bottom, y + 1);
    }
  }
  return left < right && top < bottom ? [left, top, right, bottom] : null;
}

function usable(bounds: DetailMaskBounds | null): bounds is DetailMaskBounds {
  return bounds !== null && bounds[2] - bounds[0] >= 6 && bounds[3] - bounds[1] >= 6;
}

function contains(mask: DetailMask, x: number, y: number): boolean {
  return x >= 0 && y >= 0 && x < mask.width && y < mask.height &&
    mask.pixels[y * mask.width + x] !== 0;
}

function sampleBox(mask: DetailMask, [left, top, right, bottom]: DetailMaskBounds, u: number, v: number) {
  return contains(mask, Math.floor(left + (u + 1) * (right - left) / 2),
    Math.floor(top + (v + 1) * (bottom - top) / 2));
}

const shellGrid = Array.from({ length: GRID_WIDTH * GRID_HEIGHT }, (_, i): DetailPoint => [
  (2 * ((i % GRID_WIDTH) + 0.5) / GRID_WIDTH - 1) * GRID_EXTENT,
  (2 * (Math.floor(i / GRID_WIDTH) + 0.5) / GRID_HEIGHT - 1) * GRID_EXTENT,
]);

export function initialDetailSilhouetteIoU(source: DetailMask, target: DetailMask): number {
  const sourceBounds = detailMaskBounds(source);
  const targetBounds = detailMaskBounds(target);
  if (!usable(sourceBounds) || !usable(targetBounds)) return 0;
  let shared = 0;
  let union = 0;
  for (const [x, y] of shellGrid) {
    const a = sampleBox(source, sourceBounds, x, y);
    const b = sampleBox(target, targetBounds, x, y);
    shared += Number(a && b);
    union += Number(a || b);
  }
  return shared / Math.max(1, union);
}

function allowed([a, b, c, d, e, f, g, h]: Warp): boolean {
  // Limit the search to small deformations and keep the perspective denominator positive.
  return a >= 0.52 && a <= 1.65 && e >= 0.52 && e <= 1.65 &&
    Math.abs(b) <= 0.65 && Math.abs(d) <= 0.56 && Math.abs(c) <= 0.59 && Math.abs(f) <= 0.56 &&
    1 - Math.abs(g) - Math.abs(h) > 0.45 && a * e - b * d > 0.36;
}

/** Fits one candidate carrier. Validate its interior relief before trusting its materials. */
export function registerDetailSilhouettes(
  source: DetailMask,
  target: DetailMask,
  active = () => true,
): DetailFit | null {
  const sourceBounds = detailMaskBounds(source);
  const targetBounds = detailMaskBounds(target);
  if (!usable(sourceBounds) || !usable(targetBounds) || !active()) return null;
  const targetSamples = Uint8Array.from(shellGrid, ([x, y]) => Number(sampleBox(target, targetBounds, x, y)));

  function score(warp: Warp) {
    if (!allowed(warp)) return 0;
    const [a, b, c, d, e, f, g, h] = warp;
    let shared = 0;
    let union = 0;
    for (let i = 0; i < shellGrid.length; i++) {
      const [x, y] = shellGrid[i];
      const p = 1 / (g * x + h * y + 1);
      const sourceOn = Number(sampleBox(source, sourceBounds!, (a * x + b * y + c) * p, (d * x + e * y + f) * p));
      shared += targetSamples[i] & sourceOn;
      union += targetSamples[i] | sourceOn;
    }
    return shared / Math.max(1, union);
  }

  const identity: Warp = [1, 0, 0, 0, 1, 0, 0, 0];
  const initial = score(identity);
  let bestScore = initial;
  let best = identity;
  const starts: Warp[] = [identity, [1, 0, 0.12, 0, 1, -0.1, -0.16, 0], [1, 0, -0.12, 0, 1, 0.1, 0.16, 0]];
  const searchOrder = [2, 5, 1, 3, 0, 4, 6, 7] as const;
  for (const start of starts) {
    const warp: Warp = [...start];
    let value = score(warp);
    for (const radius of [0.135, 0.065, 0.027, 0.013, 0.006]) {
      if (!active()) return null;
      for (let round = 0; round < 4; round++) {
        const before = value;
        for (const index of searchOrder) {
          const original = warp[index];
          let chosen = original;
          for (const direction of [-1, 1]) {
            warp[index] = original + direction * radius;
            const candidate = score(warp);
            if (candidate > value) {
              value = candidate;
              chosen = warp[index];
            }
          }
          warp[index] = chosen;
        }
        if (value === before) break;
      }
    }
    if (value > bestScore) {
      bestScore = value;
      best = warp;
    }
  }
  return {
    silhouetteIoU: bestScore,
    initialSilhouetteIoU: initial,
    sourceBounds,
    targetBounds,
    sourceSize: [source.width, source.height],
    targetSize: [target.width, target.height],
    targetToSourceWarp: best,
  };
}

/** Returns full-source-image normalized coordinates for a full-target-image point. */
export function mapDetailPoint(fit: DetailFit, [x, y]: DetailPoint): DetailPoint {
  const [targetLeft, targetTop, targetRight, targetBottom] = fit.targetBounds;
  const [sourceLeft, sourceTop, sourceRight, sourceBottom] = fit.sourceBounds;
  const [a, b, c, d, e, f, g, h] = fit.targetToSourceWarp;
  const u = 2 * (x * fit.targetSize[0] - targetLeft) / (targetRight - targetLeft) - 1;
  const v = 2 * (y * fit.targetSize[1] - targetTop) / (targetBottom - targetTop) - 1;
  const p = 1 / (g * u + h * v + 1);
  return [
    (sourceLeft + (0.5 + 0.5 * (a * u + b * v + c) * p) * (sourceRight - sourceLeft)) / fit.sourceSize[0],
    (sourceTop + (0.5 + 0.5 * (d * u + e * v + f) * p) * (sourceBottom - sourceTop)) / fit.sourceSize[1],
  ];
}

function matchesSize(mask: DetailMask, [width, height]: DetailPoint) {
  return validMask(mask) && mask.width === width && mask.height === height;
}

export function projectReferenceDetail(
  sourceMaterial: DetailMask, targetCarrier: DetailMask, fit: DetailFit,
): DetailMask | null {
  if (!matchesSize(sourceMaterial, fit.sourceSize) || !matchesSize(targetCarrier, fit.targetSize)) return null;
  const { width, height } = targetCarrier;
  const [left, top, right, bottom] = fit.targetBounds;
  const pixels = new Uint8Array(width * height);
  for (let y = top; y < bottom; y++) {
    for (let x = left; x < right; x++) {
      if (!contains(targetCarrier, x, y)) continue;
      const [sx, sy] = mapDetailPoint(fit, [(x + 0.5) / width, (y + 0.5) / height]);
      pixels[y * width + x] = Number(contains(sourceMaterial,
        Math.floor(sx * sourceMaterial.width), Math.floor(sy * sourceMaterial.height)));
    }
  }
  return { width, height, pixels };
}

export interface DetailEdgeSupport {
  boundaryPixels: number;
  supportedPixels: number;
  supportedFraction: number;
  meanDistancePixels: number;
}

/** Checks the transferred material boundary against already isolated neutral relief edges. */
export function measureDetailEdgeSupport(
  targetCarrier: DetailMask, targetReliefEdges: DetailMask, projected: DetailMask,
): DetailEdgeSupport | null {
  const { width, height } = targetCarrier;
  if (!validMask(targetCarrier) || !matchesSize(targetReliefEdges, [width, height]) ||
      !matchesSize(projected, [width, height])) return null;
  const tolerance = Math.max(2, Math.floor(Math.max(width, height) * 0.012));
  const limit = tolerance * 5;
  const distances = new Uint16Array(width * height);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = y * width + x;
      let distance = targetCarrier.pixels[i] && targetReliefEdges.pixels[i] ? 0 : limit;
      if (x > 0) distance = Math.min(distance, distances[i - 1] + 1);
      if (y > 0) distance = Math.min(distance, distances[i - width] + 1);
      distances[i] = distance;
    }
  }
  for (let y = height - 1; y >= 0; y--) {
    for (let x = width - 1; x >= 0; x--) {
      const i = y * width + x;
      if (x + 1 < width) distances[i] = Math.min(distances[i], distances[i + 1] + 1);
      if (y + 1 < height) distances[i] = Math.min(distances[i], distances[i + width] + 1);
    }
  }

  let boundaryPixels = 0;
  let supportedPixels = 0;
  let distanceTotal = 0;
  for (let y = 1; y + 1 < height; y++) {
    for (let x = 1; x + 1 < width; x++) {
      const i = y * width + x;
      if (!projected.pixels[i] || !targetCarrier.pixels[i]) continue;
      const neighbors = [i - 1, i + 1, i - width, i + width];
      if (neighbors.some(n => !targetCarrier.pixels[n]) || neighbors.every(n => projected.pixels[n])) continue;
      boundaryPixels++;
      supportedPixels += Number(distances[i] <= tolerance);
      distanceTotal += distances[i];
    }
  }
  return {
    boundaryPixels,
    supportedPixels,
    supportedFraction: supportedPixels / Math.max(1, boundaryPixels),
    meanDistancePixels: distanceTotal / Math.max(1, boundaryPixels),
  };
}
