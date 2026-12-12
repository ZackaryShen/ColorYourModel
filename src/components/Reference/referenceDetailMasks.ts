import type { Point } from "./referenceGeometry";
import type { DetailMask } from "./referenceDetailRegistration";

type Raster = { readonly width: number; readonly height: number; readonly data: Uint8ClampedArray };

type Bounds = { left: number; right: number; top: number; bottom: number };
type Component = Bounds & { members: Uint32Array };

const luminance = (image: Raster, index: number) => {
  const i = index * 4;
  return (77 * image.data[i] + 150 * image.data[i + 1] + 29 * image.data[i + 2]) >> 8;
};

function makeMask(width: number, height: number, pixels = new Uint8Array(width * height)): DetailMask {
  return { width, height, pixels };
}

function components(mask: DetailMask, minimum = 1): Component[] {
  const { width, height } = mask;
  const seen = mask.pixels.slice();
  const queue = new Uint32Array(seen.length);
  const groups: Component[] = [];
  for (let index = 0; index < seen.length; index++) {
    if (!seen[index]) continue;
    let length = 1;
    queue[0] = index;
    seen[index] = 0;
    let left = width, top = height, right = -1, bottom = -1;
    const visit = (id: number) => {
      if (seen[id]) {
        seen[id] = 0;
        queue[length++] = id;
      }
    };
    for (let head = 0; head < length; head++) {
      const id = queue[head], x = id % width, y = Math.floor(id / width);
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
      if (x > 0) visit(id - 1);
      if (x + 1 < width) visit(id + 1);
      if (y > 0) visit(id - width);
      if (y + 1 < height) visit(id + width);
    }
    if (length >= minimum) groups.push({ left, top, right, bottom, members: queue.slice(0, length) });
  }
  return groups.sort((a, b) => b.members.length - a.members.length);
}

function componentMask(group: Component, width: number, height: number, fillHoles: boolean): DetailMask {
  const mask = makeMask(width, height);
  for (const id of group.members) mask.pixels[id] = 1;
  if (!fillHoles) return mask;
  // Flood the empty exterior in the bounded window. Closed islands of paint within
  // the carrier are interior for registration, even though their colors differ.
  const { left, right, top, bottom } = group;
  const w = right - left + 3, h = bottom - top + 3;
  const exterior = makeMask(w, h);
  exterior.pixels.fill(1);
  for (const id of group.members) {
    const x = id % width, y = Math.floor(id / width);
    exterior.pixels[(y - top + 1) * w + x - left + 1] = 0;
  }
  const holes = components(exterior);
  const outside = holes.find(c => c.members[0] === 0);
  if (!outside) return mask;
  for (const id of outside.members) exterior.pixels[id] = 0;
  for (let y = top; y <= bottom; y++)
    for (let x = left; x <= right; x++)
      if (exterior.pixels[(y - top + 1) * w + x - left + 1]) mask.pixels[y * width + x] = 1;
  return mask;
}

function morphology(mask: DetailMask, radius: number, grow: boolean): DetailMask {
  if (!radius) return mask;
  const { width, height, pixels } = mask;
  const horizontal = new Uint8Array(pixels.length), output = new Uint8Array(pixels.length);
  const span = radius * 2 + 1, limit = grow ? 1 : span;
  for (let y = 0; y < height; y++) {
    let count = 0, i = y * width;
    for (let dx = 0; dx <= radius && dx < width; dx++) count += pixels[i + dx];
    for (let x = 0; x < width; x++) {
      horizontal[i + x] = Number(count >= limit);
      if (x >= radius) count -= pixels[i + x - radius];
      if (x + radius + 1 < width) count += pixels[i + x + radius + 1];
    }
  }
  for (let x = 0; x < width; x++) {
    let count = 0;
    for (let dy = 0; dy <= radius && dy < height; dy++) count += horizontal[dy * width + x];
    for (let y = 0; y < height; y++) {
      output[y * width + x] = Number(count >= limit);
      if (y >= radius) count -= horizontal[(y - radius) * width + x];
      if (y + radius + 1 < height) count += horizontal[(y + radius + 1) * width + x];
    }
  }
  return makeMask(width, height, output);
}

function aspect(bounds: Bounds) {
  return (bounds.right - bounds.left + 1) / (bounds.bottom - bounds.top + 1);
}

function modelComponent(image: Raster) {
  const { width, height, data } = image;
  const sample = [0, (width - 1) * 4, (height - 1) * width * 4, (width * height - 1) * 4];
  const background = [0, 1, 2].map(channel =>
    sample.map(i => data[i + channel]).sort((a, b) => a - b)[1]);
  const foreground = makeMask(width, height);
  for (let i = 0; i < foreground.pixels.length; i++) {
    const k = i * 4;
    const distance = (data[k] - background[0]) ** 2 + (data[k + 1] - background[1]) ** 2 +
      (data[k + 2] - background[2]) ** 2;
    foreground.pixels[i] = Number(distance > 48 ** 2);
  }
  return components(foreground, Math.ceil(width * height * .03))[0];
}

export function modelGuideHasFilledProfile(guide: Raster): boolean {
  const side = guide.width / 2;
  if (!Number.isInteger(side) || side < 32 || (guide.height !== side && guide.height !== side * 2)) return false;
  // The guide's top row shows opposite broad faces. A real frame leaves large areas of empty
  // background inside the part, even when ridges or paint look like rims in the photograph.
  return [0, side].every(left => {
    const data = new Uint8ClampedArray(side * side * 4);
    for (let y = 0; y < side; y++) {
      const start = (y * guide.width + left) * 4;
      data.set(guide.data.subarray(start, start + side * 4), y * side * 4);
    }
    const main = modelComponent({ data, width: side, height: side });
    if (!main) return false;
    const boxArea = (main.right - main.left + 1) * (main.bottom - main.top + 1);
    if (main.members.length * 2 < boxArea) return false;
    const enclosed = componentMask(main, side, side, true).pixels.reduce((sum, pixel) => sum + pixel, 0);
    // Allow tiny holes and compression gaps, which do not make a plate into a frame.
    return (enclosed - main.members.length) * 25 <= enclosed;
  });
}

export function modelDetailMasks(image: Raster): { carrier: DetailMask; relief: DetailMask } | undefined {
  const { width, height } = image;
  const main = modelComponent(image);
  if (!main) return;
  const carrier = componentMask(main, width, height, true);
  const inside = morphology(carrier, Math.max(2, Math.round(Math.min(width, height) * .012)), false);
  const relief = makeMask(width, height);
  const luma = Uint8Array.from(relief.pixels, (_, i) => luminance(image, i));
  for (let y = main.top + 1; y < main.bottom; y++) {
    for (let x = main.left + 1; x < main.right; x++) {
      const i = y * width + x;
      if (!inside.pixels[i]) continue;
      const gx = 2 * (luma[i + 1] - luma[i - 1]) +
        luma[i + width + 1] - luma[i + width - 1] + luma[i - width + 1] - luma[i - width - 1];
      const gy = 2 * (luma[i + width] - luma[i - width]) +
        luma[i + width + 1] - luma[i - width + 1] + luma[i + width - 1] - luma[i - width - 1];
      relief.pixels[i] = Number(gx * gx + gy * gy >= 31 ** 2);
    }
  }
  return { carrier, relief };
}

export function photoDetailCarriers(image: Raster, target: DetailMask): DetailMask[] {
  const { width, height } = image;
  const targetComponent = components(target)[0];
  if (!targetComponent) return [];
  const ratio = aspect(targetComponent), size = width * height;
  const gray = Uint8Array.from({ length: size }, (_, i) => luminance(image, i));
  const masks: DetailMask[] = [];
  const bounds = new Set<string>();
  const thresholdLevels = [28, 45, 62, 79, 96, 113, 132, 150, 168, 187, 206, 224, 239];
  for (const level of thresholdLevels) for (const dark of [true, false]) {
    const threshold = makeMask(width, height, gray.map(y => Number(dark ? y < level : y > level)));
    for (const passes of [0, 1, 2]) {
      const joined = morphology(morphology(threshold, passes, true), passes, false);
      for (const piece of components(joined, Math.ceil(size * .007)).slice(0, 10)) {
        const { left, top, right, bottom } = piece;
        const shape = aspect(piece) / ratio;
        const coverage = piece.members.length / ((right - left + 1) * (bottom - top + 1));
        if (left < 2 || top < 2 || right >= width - 2 || bottom >= height - 2 ||
            piece.members.length > size * .48 || shape < .45 || shape > 1.75 || coverage < .22)
          continue;
        const key = [left, top, right, bottom].map(x => x >> 1).join(",");
        if (bounds.has(key)) continue;
        bounds.add(key);
        masks.push(componentMask(piece, width, height, true));
      }
    }
  }
  return masks;
}

function colorChannels([r, g, b]: number[]) {
  const value = Math.max(r, g, b), delta = value - Math.min(r, g, b);
  const hue = !delta ? 0 : value === r ? ((g - b) / delta + 6) % 6
    : value === g ? 2 + (b - r) / delta : 4 + (r - g) / delta;
  return { hue, sat: value ? delta / value : 0, value };
}

export function photoDetailMaterial(
  image: Raster, carrier: DetailMask, color: string, point: Point,
): { mask: DetailMask; sourcePoint: Point } | undefined {
  if (!/^#[0-9a-f]{6}$/i.test(color)) return;
  const { width, height, data } = image;
  const sampled = colorChannels([1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16)));
  const inside = morphology(carrier, Math.max(1, Math.round(Math.min(width, height) * .004)), false);
  const candidates = makeMask(width, height);
  for (let i = 0; i < candidates.pixels.length; i++) {
    if (!inside.pixels[i]) continue;
    const k = i * 4, base = colorChannels([data[k], data[k + 1], data[k + 2]]);
    const difference = Math.abs(base.hue - sampled.hue);
    candidates.pixels[i] = Number(sampled.sat > .24
      ? Math.min(difference, 6 - difference) < .39 && base.sat > sampled.sat * .48 &&
        base.value > sampled.value * .47
      : base.sat < .3 && Math.abs(base.value - sampled.value) < 60);
  }
  const maxDistance = Math.min(width, height) * .05;
  const x = point[0] * (width - 1), y = point[1] * (height - 1);
  const possible = components(candidates, Math.max(8, Math.ceil(width * height * .0005)));
  const matches = [];
  for (const group of possible) {
    let nearest = -1, distance = maxDistance;
    for (const id of group.members) {
      const dx = id % width - x, dy = Math.floor(id / width) - y;
      const gap = Math.hypot(dx, dy);
      if (gap < distance) { distance = gap; nearest = id; }
    }
    if (nearest !== -1) matches.push({ group, nearest, distance });
  }
  matches.sort((a, b) => a.distance - b.distance);
  const first = matches[0];
  if (!first || matches[1]?.distance <= first.distance + 2) return;
  const mask = componentMask(first.group, width, height, false);
  const margin = Math.max(1, Math.round(Math.min(width, height) * .009));
  const interior = morphology(mask, margin, false);
  let witness = first.nearest, nearestInterior = Infinity;
  for (const id of first.group.members) {
    if (!interior.pixels[id]) continue;
    const gap = Math.hypot(id % width - x, Math.floor(id / width) - y);
    if (gap < nearestInterior) {
      nearestInterior = gap;
      witness = id;
    }
  }
  return {
    mask,
    sourcePoint: [(witness % width) / (width - 1), Math.floor(witness / width) / (height - 1)],
  };
}
