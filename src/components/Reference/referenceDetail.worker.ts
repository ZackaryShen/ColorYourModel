import type { SemanticRegion } from "./semanticReference";
import { modelDetailMasks, photoDetailCarriers, photoDetailMaterial } from "./referenceDetailMasks";
import {
  initialDetailSilhouetteIoU, measureDetailEdgeSupport, projectReferenceDetail, registerDetailSilhouettes,
} from "./referenceDetailRegistration";
import { traceReferenceDetailOutline } from "./referenceDetailOutline";

export interface DetailRegistrationRequest {
  target: ImageData;
  photos: Record<number, ImageData>;
  regions: SemanticRegion[];
}

interface DetailRegistrationResult {
  regionIndex: number;
  geometry: Pick<SemanticRegion, "contour" | "anchor" | "evidence">;
}

self.onmessage = ({ data }: MessageEvent<DetailRegistrationRequest>) => {
  try {
    self.postMessage(registerDetails(data));
  } catch (error) {
    self.postMessage({ error: String(error) });
  }
};

function registerDetails({ target, photos, regions }: DetailRegistrationRequest): DetailRegistrationResult[] {
  const model = modelDetailMasks(target);
  if (!model) return [];
  const result: DetailRegistrationResult[] = [];
  for (const [reference, photo] of Object.entries(photos)) {
    const image = Number(reference);
    const sourceFits = photoDetailCarriers(photo, model.carrier)
      .map(carrier => ({ carrier, initial: initialDetailSilhouetteIoU(carrier, model.carrier) }))
      .filter(p => p.initial >= .55)
      .sort((a, b) => b.initial - a.initial)
      .slice(0, 10)
      .map(({ carrier }) => ({ carrier, fit: registerDetailSilhouettes(carrier, model.carrier) }))
      .flatMap(({ carrier, fit }) => fit && fit.silhouetteIoU >= .87 ? [{ carrier, fit }] : [])
      .sort((a, b) => b.fit.silhouetteIoU - a.fit.silhouetteIoU);
    const best = sourceFits[0];
    if (!best) continue;

    for (const [regionIndex, region] of regions.entries()) {
      if (region.evidence.image !== image || !region.projection || !region.color) continue;
      const material = photoDetailMaterial(photo, best.carrier, region.color, region.evidence.point);
      if (!material) continue;
      const projected = projectReferenceDetail(material.mask, model.carrier, best.fit);
      if (!projected) continue;
      const support = measureDetailEdgeSupport(model.carrier, model.relief, projected);
      if (!support || support.boundaryPixels < 12 || support.supportedFraction < .63) continue;
      const geometry = traceReferenceDetailOutline(projected);
      if (geometry) result.push({ regionIndex, geometry: { ...geometry, evidence: { image, point: material.sourcePoint } } });
    }
  }
  return result;
}
