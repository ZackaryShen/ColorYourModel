import type { SemanticRegion } from "./semanticReference";
import type { DetailRegistrationRequest } from "./referenceDetail.worker";
import { modelGuideHasFilledProfile } from "./referenceDetailMasks";

const MAX_SIZE = 420;

async function readImage(url: string): Promise<ImageData> {
  const response = await fetch(url);
  const bitmap = await createImageBitmap(await response.blob());
  try {
    const ratio = Math.min(1, MAX_SIZE / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * ratio));
    canvas.height = Math.max(1, Math.round(bitmap.height * ratio));
    const context = canvas.getContext("2d", { willReadFrequently: true });
    if (!context) throw Error("Could not read reference image pixels");
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return context.getImageData(0, 0, canvas.width, canvas.height);
  } finally {
    bitmap.close();
  }
}

export async function readFilledModelGuide(url: string): Promise<boolean> {
  return modelGuideHasFilledProfile(await readImage(url));
}

export async function bindRegisteredDetails(
  regions: SemanticRegion[],
  targetUrl: string,
  references: readonly { url: string }[],
): Promise<SemanticRegion[]> {
  const details = regions.filter(region => region.projection);
  if (!details.length) return regions;
  const used = [...new Set(details.map(region => region.evidence.image))];
  const [target, photos] = await Promise.all([
    readImage(targetUrl),
    Promise.all(used.map(async index => [index, await readImage(references[index - 1].url)] as const)),
  ]);
  const worker = new Worker(new URL("./referenceDetail.worker.ts", import.meta.url), { type: "module" });
  try {
    const verified = await new Promise<Array<{
      regionIndex: number;
      geometry: Pick<SemanticRegion, "contour" | "anchor" | "evidence">;
    }>>((resolve, reject) => {
      worker.onmessage = ({ data }) => {
        if (Array.isArray(data)) resolve(data);
        else reject(Error(data.error));
      };
      worker.onerror = reject;
      const request: DetailRegistrationRequest = {
        target, photos: Object.fromEntries(photos), regions,
      };
      worker.postMessage(request, [target.data.buffer, ...photos.map(([, photo]) => photo.data.buffer)]);
    });
    const byRegion = new Map(verified.map(({ regionIndex, geometry }) => [regionIndex, geometry]));
    return regions.flatMap((region, index) => {
      if (!region.projection) return [region];
      const geometry = byRegion.get(index);
      return geometry ? [{ ...region, ...geometry, projection: undefined }] : [];
    });
  } finally {
    worker.terminate();
  }
}
