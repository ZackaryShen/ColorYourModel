/// <reference lib="webworker" />
import { tireBandFromPhotos, tireBandsFromGeometry } from "./referenceTires";
import type { RimReferencePixels } from "./referenceRim";
import type { MeshData } from "../../types/mesh";

export type TireJob = {
  mesh: Pick<MeshData, "faces" | "vertices">;
  ranges: { firstFace: number; endFace: number }[];
  images: { slot: number; pixels: RimReferencePixels }[];
};

export type TireResult = NonNullable<ReturnType<typeof tireBandFromPhotos>> & {
  slot: number;
  faces: number[];
  rimFaces: number[];
};

self.onmessage = ({ data }: MessageEvent<TireJob>) => {
  const band = tireBandFromPhotos(data.images);
  const faces = band && tireBandsFromGeometry(data.mesh, data.ranges, band.inner, band.spacing, band.rimPoint !== null);
  self.postMessage({ band: faces ? { ...band, ...faces } : null });
};
