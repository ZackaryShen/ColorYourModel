import type { VisibleRegions } from "./geometryEvidence";

type Circle = { x: number; y: number; r: number };
type Pair = [Circle, Circle];
type Pixels = Pick<ImageData, "width" | "height" | "data">;

// A projective map in the plane of the motorcycle. The radius ratio sets
// the relative depth at each axle. Skew and height leave both hubs fixed.
export function axlePlane([a, b]: Pair, [l, r]: Pair, skew = 0, height = 1) {
  const left = l.r / a.r,
    right = r.r / b.r;
  return (x: number, y: number) => {
    const u = (x - a.x) / (b.x - a.x);
    const denom = (1 - u) * right + u * left;
    if (denom <= 0) return [NaN, NaN];
    const t = (u * left) / denom;
    const offset = ((y - a.y - (b.y - a.y) * u) * left * right) / denom;
    return [l.x + t * (r.x - l.x) - offset * skew, l.y + t * (r.y - l.y) + offset * height];
  };
}

// Score foreground/background pairs straddling the projected outline.
// Markings, text and dark objects away from the outline cannot add votes.
export function fitOblique(view: VisibleRegions, model: Pair, wheels: Pair, photo: Pixels) {
  const { silhouette, columns } = view;
  const { width, height, data } = photo;
  const alpha = data[3] < 128 && data[data.length - 1] < 128;
  const light = (x: number, y: number) => {
    if (!(x >= 0 && x < width && y >= 0 && y < height)) return NaN;
    const k = 4 * (Math.floor(y) * width + Math.floor(x));
    return alpha ? 1 - data[k + 3] / 255 : (data[k] + 2 * data[k + 1] + data[k + 2]) / 1020;
  };
  const radius = (model[0].r + model[1].r) / 2;
  const step = Math.max(2, Math.round(radius / 6));
  const contour: number[][] = [];
  const directions = [
    [0, -1],
    [0, 1],
    [1, 0],
    [-1, 0],
  ];
  for (let y = step; y < Math.min(model[0].y, model[1].y) - step; y++) {
    for (let x = step; x < columns - step; x++) {
      const i = y * columns + x;
      if (!silhouette[i]) continue;
      for (const [dx, dy] of directions) {
        const d = dx + dy * columns;
        if (!silhouette[i + d] && !silhouette[i + step * d] && silhouette[i - step * d]) {
          contour.push([x + 0.5, y + 0.5, dx * step, dy * step]);
        }
      }
    }
  }
  // Decimate the contour, never the grid: parallel edges may share the same pixel parity.
  const stride = Math.ceil(contour.length / 512);
  const samples = stride <= 1 ? contour : contour.filter((_, i) => i % stride === 0);
  function score(map: ReturnType<typeof axlePlane>) {
    let total = 0;
    for (const [x, y, dx, dy] of samples) {
      const [ox, oy] = map(x + dx, y + dy),
        [ix, iy] = map(x - dx, y - dy);
      const contrast = light(ox, oy) - light(ix, iy);
      if (Number.isFinite(contrast)) total += contrast;
    }
    return total / samples.length;
  }
  const base = axlePlane(model, wheels);
  if (samples.length < 40) return base;
  const start = score(base);
  let best = start,
    result = base;
  // Limit pitch changes to ~14 degrees and vertical scale to ±15%.
  for (let tilt = -5; tilt <= 5; tilt++)
    for (let scale = -3; scale <= 3; scale++) {
      const map = axlePlane(model, wheels, tilt * 0.05, 1 + scale * 0.05);
      const quality = score(map);
      if (quality > best) {
        best = quality;
        result = map;
      }
    }
  return best > Math.max(0.12, start + 0.04) ? result : base;
}
