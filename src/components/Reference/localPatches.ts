import { inside, isSimple } from "./referenceGeometry";
import { traceFurEdge } from "./traceFurEdge";
import type { VisionAnalysis, VisionPatch, VisionPoint } from "./vision";

// Otsu separates the two luminance populations; limit it to dark markings so a
// nearly white photo does not turn its background shadows into eye patches.
function darkThreshold(histogram: Uint32Array, sampleCount: number): number {
  let total = 0;
  for (let value = 0; value < 256; value++) total += histogram[value] * value;
  let leftCount = 0,
    leftSum = 0,
    bestScore = 0,
    threshold = 85;
  for (let value = 0; value < 255; value++) {
    leftCount += histogram[value];
    leftSum += histogram[value] * value;
    if (!leftCount || leftCount === sampleCount) continue;
    const rightCount = sampleCount - leftCount;
    const contrast = leftSum / leftCount - (total - leftSum) / rightCount;
    const score = leftCount * rightCount * contrast * contrast;
    if (score > bestScore) {
      bestScore = score;
      threshold = value;
    }
  }
  return Math.min(150, Math.max(85, threshold));
}

function sampleLuminance(image: ImageData) {
  const scale = Math.min(1, 256 / Math.max(image.width, image.height));
  const w = Math.max(1, Math.round(image.width * scale));
  const h = Math.max(1, Math.round(image.height * scale));
  const luminanceValues = new Uint8Array(w * h);
  const histogram = new Uint32Array(256);
  for (let y = 0; y < h; y++)
    for (let x = 0; x < w; x++) {
      const ix = Math.min(
        image.width - 1,
        Math.floor(((x + 0.5) * image.width) / w),
      );
      const iy = Math.min(
        image.height - 1,
        Math.floor(((y + 0.5) * image.height) / h),
      );
      const k = (ix + iy * image.width) * 4;
      const [r, g, b, a] = image.data.subarray(k, k + 4);
      const luminance =
        a > 160 ? Math.round(0.2126 * r + 0.7152 * g + 0.0722 * b) : 255;
      luminanceValues[y * w + x] = luminance;
      histogram[luminance]++;
    }
  const threshold = darkThreshold(histogram, w * h);
  return { luminanceValues, w, h, threshold };
}

// A local preview for near-frontal, light-background references. It finds dark
// components only; semantic identity and target placement require the user or provider.
export function extractLocalPatches(image: ImageData): VisionAnalysis {
  const { luminanceValues, w, h, threshold } = sampleLuminance(image);
  const bestBySide = new Map<VisionPatch["side"], VisionPatch>();
  // Lower the threshold when a shadow joins one eye to the nose.
  for (const level of new Set([threshold, Math.min(threshold, 110), Math.min(threshold, 95), Math.min(threshold, 85), Math.min(threshold, 75)])) {
    const patches = extractAtThreshold(luminanceValues, w, h, level);
    if (patches.length === 2) return localResult(patches);
    for (const patch of patches) {
      if (!bestBySide.has(patch.side)) bestBySide.set(patch.side, patch);
    }
  }
  return localResult([...bestBySide.values()]);
}

function extractAtThreshold(luminance: Uint8Array, w: number, h: number, threshold: number, hint?: VisionPatch): VisionPatch[] {
  const mask = luminance.map((value) => Number(value <= threshold));
  const queue = new Int32Array(w * h);
  const candidates: { score: number; patch: VisionPatch }[] = [];
  for (let start = 0; start < mask.length; start++) {
    if (!mask[start]) continue;
    let length = 1,
      sumX = 0,
      sumY = 0,
      minX = w,
      minY = h,
      maxX = 0,
      maxY = 0;
    queue[0] = start;
    mask[start] = 0;
    function visit(i: number) {
      if (mask[i]) {
        mask[i] = 0;
        queue[length++] = i;
      }
    }
    for (let read = 0; read < length; read++) {
      const i = queue[read],
        x = i % w,
        y = Math.floor(i / w);
      sumX += x;
      sumY += y;
      minX = Math.min(minX, x);
      maxX = Math.max(maxX, x);
      minY = Math.min(minY, y);
      maxY = Math.max(maxY, y);
      if (x > 0) visit(i - 1);
      if (x < w - 1) visit(i + 1);
      if (y > 0) visit(i - w);
      if (y < h - 1) visit(i + w);
    }
    const xMean = sumX / length,
      yMean = sumY / length;
    const cx = (xMean + 0.5) / w,
      cy = (yMean + 0.5) / h;
    const area = length / (w * h);
    // Reject clipped backgrounds, the midline nose, and ear/limb extremes.
    if (
      area < 0.001 ||
      area > 0.15 ||
      minX === 0 ||
      minY === 0 ||
      maxX === w - 1 ||
      maxY === h - 1 ||
      (!hint && (cy < 0.2 ||
      cy > 0.7 ||
      Math.abs(0.5 - cx) < 0.055 ||
      Math.abs(0.5 - cx) > 0.37))
    )
      continue;
    // A marking can reach the centreline. A component crossing to the
    // opposite cheek is likely joined to cast shadow around the nose.
    if (!hint && (cx > 0.5 ? minX / w < 0.48 : maxX / w > 0.52)) continue;
    const anchor = hint?.referenceAnchor;
    if (anchor && (anchor[0] < minX / w || anchor[0] > (maxX + 1) / w ||
        anchor[1] < minY / h || anchor[1] > (maxY + 1) / h)) continue;
    const sectors = 24;
    const ring: (VisionPoint | undefined)[] = Array(sectors);
    const maxRadius = new Float64Array(sectors);
    for (let j = 0; j < length; j++) {
      const x = queue[j] % w,
        y = Math.floor(queue[j] / w);
      const dx = x - xMean,
        dy = y - yMean;
      const bin = Math.min(
        sectors - 1,
        Math.floor(((Math.atan2(dy, dx) + Math.PI) * sectors) / (2 * Math.PI)),
      );
      const radius = dx * dx + dy * dy;
      if (radius > maxRadius[bin]) {
        maxRadius[bin] = radius;
        ring[bin] = [(x + 0.5) / w, (y + 0.5) / h];
      }
    }
    const contour = ring.filter((v): v is VisionPoint => !!v);
    if (contour.length < 6) continue;
    if (anchor && !inside(anchor, contour)) continue;
    const side = hint?.side ?? (cx > 0.5 ? "left" : "right");
    const score =
      Math.sqrt(area) /
      (1 + 8 * Math.abs(cy - 0.43) + 5 * Math.abs(Math.abs(0.5 - cx) - 0.18));
    candidates.push({
      score,
      patch: {
        side,
        contour,
        referenceAnchor: [cx, cy],
        targetAnchor: null,
        reason: "本地暗色区域，需核对 / Verify this local dark region",
      },
    });
  }
  const patches: VisionPatch[] = [];
  for (const side of ["left", "right"]) {
    const best = candidates
      .filter((c) => c.patch.side === side)
      .sort((a, b) => b.score - a.score)[0];
    if (best) patches.push(best.patch);
  }
  return patches;
}

function localResult(patches: VisionPatch[]): VisionAnalysis {
  return {
    patches,
    message: patches.length
      ? "本地暗色提取 · 请核对轮廓 / Local dark-region extraction · check contours"
      : "没有可用暗色区域 / No usable dark region",
  };
}

// Refine only a side the model traced. The image component must enclose the
// same eye and agree with its footprint; a second view cannot supply this edge.
export function refineVisionOutlines(patches: VisionPatch[], image: ImageData): VisionPatch[] {
  if (!patches.some(p => p.contour.length && p.referenceAnchor)) return patches;
  const { luminanceValues, w, h, threshold } = sampleLuminance(image);
  return patches.map(patch => {
    const anchor = patch.referenceAnchor;
    if (!anchor || !patch.contour.length) return patch;
    // A recognized eye may be anywhere in a full-body or multi-subject photograph.
    for (const level of new Set([threshold, 95, 75])) {
      const outline = extractAtThreshold(luminanceValues, w, h, Math.min(threshold, level), patch)[0]?.contour;
      if (!outline || !isSimple(outline) || patch.innerContour?.some(p => !inside(p, outline))) continue;
      if (agreesWithPatch(patch.contour, outline)) return { ...patch, contour: outline };
    }
    const outline = traceFurEdge(patch.contour, image);
    return outline && inside(anchor, outline) && patch.innerContour?.some(p => !inside(p, outline)) !== true &&
      agreesWithPatch(patch.contour, outline) ? { ...patch, contour: outline } : patch;
  });
}

function agreesWithPatch(semanticOutline: VisionPoint[], outline: VisionPoint[]): boolean {
  const both = [...semanticOutline, ...outline];
  const xs = both.map(p => p[0]), ys = both.map(p => p[1]);
  const x0 = Math.min(...xs), y0 = Math.min(...ys);
  const width = Math.max(...xs) - x0, height = Math.max(...ys) - y0;
  let union = 0, intersection = 0;
  // Compare the two silhouettes on a patch-relative grid so full-body shots
  // get the same agreement check as head closeups.
  const resolution = 32;
  for (let y = 0; y < resolution; y++) {
    for (let x = 0; x < resolution; x++) {
      const point: VisionPoint = [x0 + (x + 0.5) * width / resolution, y0 + (y + 0.5) * height / resolution];
      const semantic = inside(point, semanticOutline), dark = inside(point, outline);
      if (semantic || dark) union++;
      if (semantic && dark) intersection++;
    }
  }
  // A majority of the combined footprint must belong to both outlines.
  return union > 0 && intersection / union > 0.5;
}
