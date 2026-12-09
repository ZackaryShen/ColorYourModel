import type { Point } from "./referenceGeometry";

export interface RibPhotoOptions {
  side: "left" | "right";
  parity: "direct" | "reflected" | "unknown";
  /** Independently verified upper and lower material points from this photograph. */
  frame: { upper: Point; lower: Point };
  /** A source observation limits the search. Its coordinate is never returned unchecked. */
  hint: Point;
  /** Allow a wider optical search after the upper landmark has independent photo evidence. */
  allowExtendedWindow?: boolean;
}

export interface RibPhotoEvidence {
  point: Point;
  lineCount: number;
}

type Pixels = Pick<ImageData, "data" | "width" | "height">;
type Ridge = { x: number; nx: number; ny: number; gx: number; gy: number; weight: number };
type Line = { intercept: number; x0: number; x1: number; weight: number };
type Bank = { lines: Line[]; slope: number; strength: number };

function lumaField({ width, height, data }: Pixels) {
  const intensity = new Float32Array(width * height);
  for (let i = 0; i < intensity.length; i++) {
    const p = i * 4;
    intensity[i] = .2126 * data[p] + .7152 * data[p + 1] + .0722 * data[p + 2];
  }
  return intensity;
}

function bilinear(values: Float32Array, width: number, height: number, x: number, y: number) {
  x = Math.max(0, Math.min(width - 1, x));
  y = Math.max(0, Math.min(height - 1, y));
  const l = Math.floor(x), t = Math.floor(y);
  const r = Math.min(l + 1, width - 1), b = Math.min(t + 1, height - 1);
  const u = x - l, v = y - t;
  return (1 - v) * ((1 - u) * values[t * width + l] + u * values[t * width + r]) +
    v * ((1 - u) * values[b * width + l] + u * values[b * width + r]);
}

function lineBank(points: readonly Ridge[], span: number): Bank | null {
  const step = Math.max(1, .012 * span);
  let best: Bank | null = null;
  // The root of either bank is below its outer end. Rotate the outward
  // coordinate per side so both banks share the same orientation sweep.
  for (let index = 5; index <= 38; index++) {
    const slope = -.025 * index;
    const bins = new Map<number, Ridge[]>();
    for (const point of points) {
      if (Math.abs(point.gx + slope * point.gy) > 7.5) continue;
      const intercept = Math.round((point.ny - slope * point.nx) / step);
      const bucket = bins.get(intercept);
      if (bucket) bucket.push(point);
      else bins.set(intercept, [point]);
    }
    const candidates: Line[] = [];
    for (const [intercept, points] of bins) {
      // Points enter in x-major order. Break at gaps in the original visible streak.
      let first = 0, strength = 0, columns = 0;
      for (let end = 0; end < points.length; end++) {
        const current = points[end];
        if (end === first || current.x !== points[end - 1].x) columns++;
        strength += current.weight;
        if (end + 1 < points.length && points[end + 1].x - current.x <= .12 * span) continue;
        const x0 = points[first].x, x1 = current.x;
        if (x1 - x0 >= .23 * span && columns >= .4 * (x1 - x0)) {
          candidates.push({ intercept: intercept * step, x0, x1, weight: strength });
        }
        first = end + 1;
        strength = 0;
        columns = 0;
      }
    }
    candidates.sort((a, b) => b.weight - a.weight);
    const separated: Line[] = [];
    for (const candidate of candidates) {
      if (separated.every(p => Math.abs(p.intercept - candidate.intercept) >= .046 * span)) {
        separated.push(candidate);
      }
    }
    separated.sort((a, b) => a.intercept - b.intercept);
    for (const candidate of separated) {
      const close = separated.filter(line => Math.min(line.x1, candidate.x1) - Math.max(line.x0, candidate.x0) >=
        .35 * Math.min(line.x1 - line.x0, candidate.x1 - candidate.x0));
      let first = 0;
      for (let end = 0; end < close.length; end++) {
        if (end + 1 < close.length && close[end + 1].intercept - close[end].intercept <= .22 * span) continue;
        const lines = close.slice(first, end + 1);
        first = end + 1;
        if (lines.length < 4) continue;
        const strength = 6 * lines.length + lines.reduce((sum, line) => sum + line.weight, 0) / span;
        if (!best || strength > best.strength) best = { lines, slope, strength };
      }
    }
  }
  return best;
}

/** Verify an image-side bank from repeated bright ridges in the original photograph. */
export function verifySemanticReliefRibPhotoEvidence(pixels: Pixels, options: RibPhotoOptions): RibPhotoEvidence | null {
  const exact = verifyRibWindow(pixels, options);
  if (exact || !options.allowExtendedWindow || options.parity !== "direct") return exact;
  const { upper, lower } = options.frame;
  const span = lower[1] - upper[1];
  if (span <= 0 || ![...upper, ...lower].every(value => value >= 0 && value <= 1)) return null;
  const [near, far] = [1.25, 1.5].map(scale => verifyRibWindow(pixels, { ...options, frame: {
    upper, lower: [upper[0] + scale * (lower[0] - upper[0]), upper[1] + scale * span],
  } }));
  // The two different filter sizes should converge on the same material.
  return near && far && near.lineCount >= 7 && far.lineCount >= 7 &&
    Math.hypot(near.point[0] - far.point[0], near.point[1] - far.point[1]) <= .06 * span ? near : null;
}

function verifyRibWindow(pixels: Pixels, options: RibPhotoOptions): RibPhotoEvidence | null {
  const { frame: { upper, lower }, side, parity, hint } = options;
  const { width, height, data } = pixels;
  if (parity !== "direct" || width < 120 || height < 120 || data.length !== 4 * width * height ||
      ![...upper, ...lower, ...hint].every(value => value >= 0 && value <= 1)) return null;
  const ox = upper[0] * (width - 1), oy = upper[1] * (height - 1);
  const lx = lower[0] * (width - 1), ly = lower[1] * (height - 1);
  const span = ly - oy, lean = (lx - ox) / span;
  if (span < .035 * height || span > .35 * height || Math.abs(lean) > .5) return null;
  const sign = side === "left" ? -1 : 1;
  const scale = Math.min(width, height) / 400;
  const radius = Math.max(2, Math.round(1.8 * scale));
  const luma = lumaField(pixels);
  // A small binomial filter prevents JPEG ringing from counting as an independent ridge.
  const l = new Float32Array(luma.length);
  for (let y = 1; y + 1 < height; y++) for (let x = 1; x + 1 < width; x++) {
    const i = y * width + x;
    l[i] = (4 * luma[i] + 2 * (luma[i - 1] + luma[i + 1] + luma[i - width] + luma[i + width]) +
      luma[i - width - 1] + luma[i - width + 1] + luma[i + width - 1] + luma[i + width + 1]) / 16;
  }
  const colorAt = (x: number, y: number) => (Math.round(y) * width + Math.round(x)) * 4;
  const a = colorAt(ox, oy), b = colorAt(lx, ly);
  const rg = (data[a] - data[a + 1] + data[b] - data[b + 1]) / 2;
  const gb = (data[a + 1] - data[a + 2] + data[b + 1] - data[b + 2]) / 2;
  const points: Ridge[] = [];
  const left = Math.max(2, Math.floor(ox + Math.min(0, sign * 2.75 * span) - span));
  const right = Math.min(width - 2, Math.ceil(ox + Math.max(0, sign * 2.75 * span) + span));
  const top = Math.max(2 * radius + 1, Math.floor(oy - .47 * span));
  const bottom = Math.min(height - 2 * radius - 1, Math.ceil(oy + 1.47 * span));
  for (let x = left; x < right; x++) for (let y = top; y < bottom; y++) {
    const ny = y - oy, nx = sign * (x - ox - lean * ny);
    if (nx < .37 * span || nx > 2.75 * span) continue;
    const i = y * width + x, p = 4 * i;
    if (data[p + 3] < 128 || l[i] < 65 ||
        Math.abs(data[p] - data[p + 1] - rg) + Math.abs(data[p + 1] - data[p + 2] - gb) > 80) continue;
    if (l[i] - (l[i - width] + l[i + width]) / 2 < 1.2) continue;
    let above = Infinity, below = Infinity;
    for (let n = radius; n <= 2 * radius; n++) {
      above = Math.min(above, l[i - n * width]);
      below = Math.min(below, l[i + n * width]);
    }
    const contrast = l[i] - Math.max(above, below);
    if (contrast < 7) continue;
    points.push({ x, nx, ny, gx: sign * (l[i + 1] - l[i - 1]) / 2,
      gy: (l[i + width] - l[i - width]) / 2, weight: Math.min(3, contrast / 6) });
  }
  const bank = lineBank(points, span);
  if (!bank) return null;
  const middle = bank.lines[Math.floor(bank.lines.length / 2)].intercept;
  const positions = Array.from({ length: 25 }, (_, i) => (i - 12) / 4);
  const nearbyLimit = .42;
  // Repeated ridges can recover an inward-biased observation on the same side.
  const maximumOffset = bank.lines.length >= 7 ? .82 : nearbyLimit;
  let best: { point: Point; score: number; nearby: boolean } | null = null;
  for (const line of bank.lines) for (const fraction of [.3, .42, .5, .58, .7]) {
    // A boundary at the end of the bank can belong to an adjacent part.
    if (Math.abs(line.intercept - middle) > .22 * span) continue;
    const x = line.x0 + fraction * (line.x1 - line.x0);
    const y = oy + (line.intercept + bank.slope * sign * (x - ox)) / (1 + bank.slope * sign * lean);
    const cross = positions.map(offset => {
      let sample = 0;
      for (const tangent of [-3, -2, -1, 0, 1, 2, 3]) {
        sample += bilinear(luma, width, height, x + tangent * scale, y + (offset + tangent * bank.slope * sign) * scale);
      }
      return sample / 7;
    });
    const high = Math.max(...cross), low = Math.min(...cross);
    if (high - low < 12) continue;
    const peak = cross.indexOf(high);
    if (!peak || peak === cross.length - 1) continue;
    let start = peak, end = peak;
    const minimum = low + .86 * (high - low);
    while (start > 0 && cross[start - 1] >= minimum) start--;
    while (end + 1 < cross.length && cross[end + 1] >= minimum) end++;
    const yEvidence = y + (positions[start] + positions[end]) / 2 * scale;
    const offset = Math.hypot(x - hint[0] * (width - 1), yEvidence - hint[1] * (height - 1)) / span;
    // The exterior and the ribs can be the same material. Do not move an observation across the bank.
    if (offset > maximumOffset) continue;
    const nearby = offset <= nearbyLimit;
    const score = line.weight / span + (high - low) / 35 - 1.2 * Math.abs(fraction - .5) -
      4 * Math.abs(line.intercept - middle) / span - offset;
    if (!best || (nearby && !best.nearby) || (nearby === best.nearby && score > best.score)) {
      best = { score, nearby, point: [x / (width - 1), yEvidence / (height - 1)] };
    }
  }
  return best ? { point: best.point, lineCount: bank.lines.length } : null;
}

export async function findSemanticReliefRibPhotoEvidence(dataUrl: string, options: RibPhotoOptions) {
  if (options.parity !== "direct") return null;
  const image = new Image();
  image.src = dataUrl;
  try {
    await image.decode();
    const surface = document.createElement("canvas");
    const shrink = Math.min(1, 1024 / Math.max(image.naturalWidth, image.naturalHeight));
    surface.width = Math.round(image.naturalWidth * shrink);
    surface.height = Math.round(image.naturalHeight * shrink);
    const context = surface.getContext("2d", { willReadFrequently: true });
    if (!context) return null;
    context.drawImage(image, 0, 0, surface.width, surface.height);
    const data = context.getImageData(0, 0, surface.width, surface.height);
    return verifySemanticReliefRibPhotoEvidence(data, options);
  } catch {
    return null;
  }
}
