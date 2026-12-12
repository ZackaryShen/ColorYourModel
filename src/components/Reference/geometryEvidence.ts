import type { GeometryClass } from "./geometryClasses";

export interface VisibleRegions {
  columns: number;
  silhouette: Uint8Array;
  numbers: Uint8Array;
}

function bounds(mask: Uint8Array, width: number) {
  let left = width, right = -1, top = mask.length, bottom = -1;
  for (let i = 0; i < mask.length; i++) {
    if (!mask[i]) continue;
    left = Math.min(left, i % width);
    right = Math.max(right, i % width);
    top = Math.min(top, Math.floor(i / width));
    bottom = Math.max(bottom, Math.floor(i / width));
  }
  return { left, top, width: right - left + 1, height: bottom - top + 1 };
}

// Transparent reference images may carry a separate watermark in the margin.
function foreground(image: ImageData) {
  const { width, height, data } = image;
  const mask = new Uint8Array(width * height);
  let total = 0;
  for (let i = 0; i < mask.length; i++) if (data[4*i+3] >= 128) { mask[i] = 1; total++; }
  if (!total || total > .97 * mask.length) return;
  const queue = new Uint32Array(mask.length);
  for (let i = 0; i < mask.length; i++) {
    if (!mask[i]) continue;
    queue[0] = i;
    mask[i] = 0;
    let count = 1;
    for (let j = 0; j < count; j++) {
      const k = queue[j], x = k % width;
      for (const n of [x ? k-1 : -1, x+1 < width ? k+1 : -1, k-width, k+width]) {
        if (!mask[n]) continue;
        mask[n] = 0;
        queue[count++] = n;
      }
    }
    if (count > total / 2) {
      mask.fill(0);
      for (let j = 0; j < count; j++) mask[queue[j]] = 1;
      return mask;
    }
  }
}

// Use the same overlap and ambiguity gates as reference_materials::register.
// This check only rejects contradictions in aligned views. No pose is inferred.
export function matchEvidence(view: VisibleRegions, photo: ImageData) {
  const mask = foreground(photo);
  if (!mask) return;
  const target = bounds(view.silhouette, view.columns);
  const source = bounds(mask, photo.width);
  if (target.width <= 0 || target.height <= 0) return;
  let common = 0, reflected = 0, area = 0;
  for (let y = 0; y < target.height; y++) {
    const row = (target.top + y) * view.columns + target.left;
    const py = source.top + Math.floor((y + .5) / target.height * source.height);
    for (let x = 0; x < target.width; x++) {
      const px = source.left + Math.floor((x + .5) / target.width * source.width);
      const pixel = mask[py * photo.width + px];
      common += pixel * view.silhouette[row + x];
      reflected += pixel * view.silhouette[row + target.width - x - 1];
      area += pixel + view.silhouette[row + x];
    }
  }
  const iou = common / (area - common);
  if (iou < .78 || iou - reflected / (area - reflected) <= .06) return;
  return ({ evidence, numbers }: GeometryClass) => {
    const x = target.left + (evidence.point[0] * photo.width - source.left) / source.width * target.width;
    const y = target.top + (evidence.point[1] * photo.height - source.top) / source.height * target.height;
    // Allow a local offset of 1/20 of the longer axis for perspective and marker error.
    const radius = Math.max(target.width, target.height) / 20;
    for (let j = Math.max(0, Math.floor(y-radius)); j <= Math.ceil(y+radius); j++) {
      for (let i = Math.max(0, Math.floor(x-radius)); i < view.columns && i <= Math.ceil(x+radius); i++) {
        if (Math.hypot(i+.5-x, j+.5-y) <= radius && numbers.includes(view.numbers[j*view.columns+i])) return true;
      }
    }
    return false;
  };
}
