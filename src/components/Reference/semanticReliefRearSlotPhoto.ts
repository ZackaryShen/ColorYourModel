import type { Point } from "./referenceGeometry";
import type { VerifyCavitySource } from "./semanticReliefCavityPhoto";

type Pixels = Pick<ImageData, "data" | "width" | "height">;
type RearSlotHints = { panel: Point } & ({ hint: Point } | { ribs: { left: Point; right: Point } });

const SLOT_HALF_WIDTH = .09;
const ARCHIVE_HALF_HEIGHT = .022;

function sortedMedian(values: number[]) {
  values.sort((a, b) => a - b);
  const middle = (values.length - 1) / 2;
  return (values[Math.floor(middle)] + values[Math.ceil(middle)]) / 2;
}

function isUnitPoint(point: Point) {
  return point.every(value => Number.isFinite(value) && value >= 0 && value <= 1);
}

function slotSearch(options: RearSlotHints): { x: number; start: number; end: number } | null {
  const { panel } = options;
  if (!isUnitPoint(panel)) return null;
  if ("hint" in options) {
    const { hint } = options;
    if (!isUnitPoint(hint)) return null;
    const separation = panel[1] - hint[1];
    return separation >= .075 && separation <= .24 && Math.abs(panel[0] - hint[0]) <= .42 * separation
      ? { x: hint[0], start: hint[1] - .018, end: hint[1] + Math.min(.068, .60 * separation) } : null;
  }
  const { left, right } = options.ribs;
  if (!isUnitPoint(left) || !isUnitPoint(right)) return null;
  const span = right[0] - left[0];
  const x = (left[0] + right[0]) / 2;
  const bankTop = Math.min(left[1], right[1]);
  if (span < 2 * SLOT_HALF_WIDTH || Math.abs(left[1] - right[1]) > .3 * span ||
      panel[1] <= bankTop || Math.abs(panel[0] - x) > .22 * span) return null;
  // Above both banks and within the same upper/lower landmark separations as a directly observed slot.
  return { x, start: Math.max(bankTop - .35 * span, panel[1] - .24), end: Math.min(bankTop, panel[1] - .075) };
}

/** A long, pale trough must get darker into the slot and brighter toward the opposite lip. */
export function verifyRearSlotOptics({ width, height, data }: Pixels, options: RearSlotHints): Point | null {
  if (width < 120 || height < 120 || data.length !== 4 * width * height) return null;
  const search = slotSearch(options);
  if (!search) return null;
  const left = Math.round((search.x - SLOT_HALF_WIDTH) * (width - 1));
  const right = Math.round((search.x + SLOT_HALF_WIDTH) * (width - 1));
  if (left < 0 || right >= width) return null;

  const inner = Math.round(.003 * height);
  const near = Math.round(.011 * height);
  const far = Math.round(.024 * height);
  const top = Math.max(far, Math.round(search.start * (height - 1)));
  const bottom = Math.min(height - far, Math.round(search.end * (height - 1)));
  if (top >= bottom) return null;

  // Only the rows and columns used by the cross sections need to be decoded into luminance.
  const span = right - left + 1;
  const first = top - far;
  const luma = new Float64Array((bottom + far - first) * span);
  for (let y = first; y < bottom + far; y++) {
    for (let x = left; x <= right; x++) {
      const index = 4 * (y * width + x);
      luma[(y - first) * span + x - left] = .2126 * data[index] + .7152 * data[index + 1] + .0722 * data[index + 2];
    }
  }
  const samples: number[] = [];
  const columnMedian = (column: number, firstRow: number, lastRow: number) => {
    samples.length = 0;
    for (let y = firstRow; y < lastRow; y++) samples.push(luma[(y - first) * span + column]);
    return sortedMedian(samples);
  };
  const candidates: { y: number; score: number }[] = [];
  for (let y = top; y < bottom; y++) {
    const center: number[] = [], upper: number[] = [], lower: number[] = [], signed: number[] = [];
    let matching = 0;
    for (let x = 0; x < span; x++) {
      const middle = columnMedian(x, y - inner, y + inner + 1);
      const fromAbove = columnMedian(x, y - far, y - near) - middle;
      const fromBelow = columnMedian(x, y + near, y + far) - middle;
      center.push(middle);
      upper.push(fromAbove);
      lower.push(fromBelow);
      signed.push(Math.min(fromAbove, fromBelow));
      if (fromAbove > 14 && fromBelow > 14) matching++;
    }
    const coverage = matching / span;
    const centerLuma = sortedMedian(center);
    if (coverage < .75 || centerLuma < 85 || centerLuma > 225 ||
        Math.min(sortedMedian(upper), sortedMedian(lower)) < 22) continue;
    signed.sort((a, b) => a - b);
    const quartile = (signed.length - 1) / 4;
    const base = Math.floor(quartile);
    const contrast = signed[base] + (signed[Math.ceil(quartile)] - signed[base]) * (quartile - base);
    candidates.push({ y, score: contrast + 10 * coverage });
  }
  const [best, ...alternatives] = candidates.sort((a, b) => b.score - a.score || b.y - a.y);
  if (!best || alternatives.some(candidate =>
    Math.abs(candidate.y - best.y) > Math.round(.019 * height) && candidate.score + 5 >= best.score)) return null;
  return [search.x, best.y / (height - 1)];
}

function archiveProof({ width, height }: Pixels, point: Point) {
  const scale = Math.min(1, 720 / Math.max(width, height));
  const maskWidth = Math.round(width * scale), maskHeight = Math.round(height * scale);
  if (Math.min(maskWidth, maskHeight) < 120) return null;
  const left = Math.round((point[0] - SLOT_HALF_WIDTH) * (maskWidth - 1));
  const right = Math.round((point[0] + SLOT_HALF_WIDTH) * (maskWidth - 1));
  const top = Math.round((point[1] - ARCHIVE_HALF_HEIGHT) * (maskHeight - 1));
  const bottom = Math.round((point[1] + ARCHIVE_HALF_HEIGHT) * (maskHeight - 1));
  if (left < 0 || top < 0 || right >= maskWidth || bottom >= maskHeight) return null;
  const bits = new Uint8Array(Math.ceil(maskWidth * maskHeight / 8));
  for (let y = top; y <= bottom; y++) {
    for (let x = left; x <= right; x++) {
      const bit = y * maskWidth + x;
      bits[bit >> 3] |= 1 << (bit & 7);
    }
  }
  let binary = "";
  for (const byte of bits) binary += String.fromCharCode(byte);
  return { size: [maskWidth, maskHeight] as [number, number], mask: btoa(binary), point };
}

export async function findRearSlotPhotoEvidence(dataUrl: string, options: RearSlotHints,
  verify: VerifyCavitySource): Promise<{ point: Point } | null> {
  if (!dataUrl.startsWith("data:image/")) return null;
  try {
    const image = new Image();
    image.src = dataUrl;
    await image.decode();
    const surface = document.createElement("canvas");
    const scale = Math.min(1, 960 / Math.max(image.naturalWidth, image.naturalHeight));
    surface.width = Math.round(image.naturalWidth * scale);
    surface.height = Math.round(image.naturalHeight * scale);
    if (Math.min(surface.width, surface.height) < 120) return null;
    const context = surface.getContext("2d", { willReadFrequently: true });
    if (!context) return null;
    context.drawImage(image, 0, 0, surface.width, surface.height);
    const photo = context.getImageData(0, 0, surface.width, surface.height);
    const point = verifyRearSlotOptics(photo, options);
    const proof = point && archiveProof(photo, point);
    return point && proof && await verify(dataUrl, proof) ? { point } : null;
  } catch {
    return null;
  }
}
