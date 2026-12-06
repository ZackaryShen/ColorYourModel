import type { Point } from "./referenceGeometry";
import type { BracketReliefSource } from "./semanticReliefBracket";

const UPPER_CONTEXT_SHARE = 0.45;

interface BoundBracketCrop {
  dataUrl: string;
  intoCrop(point: Point): Point | null;
  intoOriginal(point: Point): Point | null;
}

function unitPoint(point: Point): boolean {
  return point.every(value => Number.isFinite(value) && value >= 0 && value <= 1);
}

export async function cropBoundBracketSource(
  dataUrl: string,
  source: BracketReliefSource,
): Promise<BoundBracketCrop | null> {
  if (!dataUrl.startsWith("data:image/")) return null;
  const [sourceWidth, sourceHeight] = source.size;
  const [x, y, w, h] = source.bounds;
  if (![sourceWidth, sourceHeight, x, y, w, h].every(Number.isInteger) ||
      x < 0 || y < 0 || w < 1 || h < 1 ||
      x + w > sourceWidth || y + h > sourceHeight) return null;

  try {
    const image = new Image();
    image.src = dataUrl;
    await image.decode();
    const width = image.naturalWidth;
    const height = image.naturalHeight;
    // Keep the visible separator above the lower surface. The bottom stays
    // at the same bound so verification cannot drift to the background below.
    const left = Math.round(x / sourceWidth * width);
    const top = Math.max(0, Math.round((y - UPPER_CONTEXT_SHARE * h) / sourceHeight * height));
    const right = Math.min(width, Math.round((x + w) / sourceWidth * width));
    const bottom = Math.min(height, Math.round((y + h) / sourceHeight * height));
    const cropWidth = right - left;
    const cropHeight = bottom - top;
    if (cropWidth < 1 || cropHeight < 1) return null;

    const canvas = document.createElement("canvas");
    canvas.width = cropWidth;
    canvas.height = cropHeight;
    const context = canvas.getContext("2d");
    if (!context) return null;
    context.drawImage(image, left, top, cropWidth, cropHeight, 0, 0, cropWidth, cropHeight);
    const cropped = canvas.toDataURL("image/jpeg", 0.94);
    if (!cropped.startsWith("data:image/jpeg")) return null;

    // All inverse coordinates use the rounded exporter bounds above.
    return {
      dataUrl: cropped,
      intoCrop(point) {
        if (!unitPoint(point)) return null;
        const local: Point = [(point[0] * width - left) / cropWidth, (point[1] * height - top) / cropHeight];
        return unitPoint(local) ? local : null;
      },
      intoOriginal(point) {
        return unitPoint(point)
          ? [(left + point[0] * cropWidth) / width, (top + point[1] * cropHeight) / height]
          : null;
      },
    };
  } catch {
    return null;
  }
}
