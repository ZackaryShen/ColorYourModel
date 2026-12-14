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

// The depth pass returns original mesh face IDs. Unnumbered surfaces still
// occlude the numbered ones and contribute to the full vehicle silhouette.
export function visibleEnd(hits: Int32Array | Uint32Array, columns: number, members: Map<number, number[]>): VisibleRegions {
  const ids = new Map<number, number>();
  for (const [id, faces] of members) for (const f of faces) ids.set(f, id);
  return {
    columns,
    silhouette: Uint8Array.from(hits, f => Number(f >= 0 && f !== 0xffffffff)),
    numbers: Uint8Array.from(hits, f => ids.get(f) ?? 0),
  };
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
export function matchEvidence(view: VisibleRegions, photo: ImageData, knownEnd = false) {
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
  // The fork and swingarm already orient an end view, whose mirror can be nearly identical.
  const lead = iou - reflected / (area - reflected);
  if (iou < .78 || (knownEnd ? lead < -.06 : lead <= .06)) return;
  function project({ evidence }: GeometryClass) {
    const x = target.left + (evidence.point[0] * photo.width - source.left) / source.width * target.width;
    const y = target.top + (evidence.point[1] * photo.height - source.top) / source.height * target.height;
    return { x, y };
  }
  const matches = (group: GeometryClass) => {
    const { x, y } = project(group);
    const { numbers } = group;
    // Allow a local offset of 1/20 of the longer axis for perspective and marker error.
    const radius = Math.max(target.width, target.height) / 20;
    for (let j = Math.max(0, Math.floor(y-radius)); j <= Math.ceil(y+radius); j++) {
      for (let i = Math.max(0, Math.floor(x-radius)); i < view.columns && i <= Math.ceil(x+radius); i++) {
        if (Math.hypot(i+.5-x, j+.5-y) <= radius && numbers.includes(view.numbers[j*view.columns+i])) return true;
      }
    }
    return false;
  };
  const sample = (group: GeometryClass) => {
    const { x, y } = project(group);
    if (x < 0 || x >= view.columns || y < 0 ||
        view.numbers[Math.floor(y)*view.columns + Math.floor(x)] !== group.numbers[0]) return;
    const [u,v] = group.evidence.point;
    return sampleColor(photo, mask, Math.floor(u*photo.width), Math.floor(v*photo.height));
  };
  return Object.assign(matches, {
    supportsMerge(a: GeometryClass, b: GeometryClass) {
      if (a.evidence.image !== b.evidence.image) return false;
      const left = sample(a), right = sample(b);
      // Allow at most 1/8 of the channel range for shading variation.
      return !!left && !!right && left.every((v,i) => Math.abs(v - right[i]) <= 32);
    },
  });
}

// Stronger than the naming tolerance. Each point must project inside its own
// mask. Compare the median of a 3×3 patch so an isolated highlight has no vote.
function sampleColor(photo: ImageData, mask: Uint8Array, x: number, y: number) {
  const channels: number[][] = [[], [], []];
  for (let j = y - 1; j <= y + 1; j++) {
    for (let i = x - 1; i <= x + 1; i++) {
      const k = j * photo.width + i;
      if (i < 0 || i >= photo.width || !mask[k]) return;
      channels.forEach((channel, c) => channel.push(photo.data[4*k+c]));
    }
  }
  return channels.map(channel => channel.sort((a,b) => a-b)[4]);
}

// Record the entire visible mask, even when the badge sits on a narrow end.
// Coordinates follow the silhouette, so padding around the render has no effect.
export function regionBounds(view: VisibleRegions) {
  const { numbers, columns } = view;
  const box = bounds(view.silhouette, columns);
  if (box.width <= 0 || box.height <= 0) return [];
  const extents = new Map<number, number[]>();
  for (let i = 0; i < numbers.length; i++) {
    const id = numbers[i];
    if (!id) continue;
    const x = i % columns - box.left, y = Math.floor(i / columns) - box.top;
    const rect = extents.get(id);
    if (!rect) extents.set(id, [x, y, x+1, y+1]);
    else {
      rect[0] = Math.min(rect[0], x);
      rect[1] = Math.min(rect[1], y);
      rect[2] = Math.max(rect[2], x+1);
      rect[3] = Math.max(rect[3], y+1);
    }
  }
  return [...extents].map(([id, [x,y,r,b]]) => [id,
    Math.floor(1000*x/box.width), Math.floor(1000*y/box.height),
    Math.ceil(1000*r/box.width), Math.ceil(1000*b/box.height)]);
}
