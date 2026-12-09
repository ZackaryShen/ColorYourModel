import type { Point } from "./referenceGeometry";
import { cavityMaskInterior, type CavityMesh, type CavityWallFaces } from "./semanticReliefCavity";
import type { CavityPhotoHost } from "./semanticReliefCavityPose";

type Pixels = Pick<ImageData, "data" | "width" | "height">;
type Side = "left" | "right";

interface SeamPoint { y: number; x: number; center: number; width: number }

function median(values: number[]) {
  values.sort((a, b) => a - b);
  const index = Math.floor(values.length / 2);
  return (values[index] + values[Math.floor((values.length - 1) / 2)]) / 2;
}

function luma(data: Uint8ClampedArray, index: number) {
  return .2126 * data[index] + .7152 * data[index + 1] + .0722 * data[index + 2];
}

/** Require a resolvable projected side and a continuous optical fold on the source photograph. */
export function verifyCavitySideSeam(photo: Pixels, projectedSide: Uint8Array, side: Side) {
  const { width, height, data } = photo;
  if (width < 120 || height < 120 || data.length !== 4 * width * height || projectedSide.length !== width * height) return null;
  const region = cavityMaskInterior(projectedSide, width, height);
  const short = Math.min(width, height);
  if (!region || region.count < .002 * projectedSide.length || region.radius < .012 * short) return null;
  const sign = side === "right" ? 1 : -1;
  const span = region.bottom - region.top;
  const rows: SeamPoint[] = [];
  const verticalRadius = Math.max(1, Math.round(short / 550));
  for (let row = 0; row < 25; row++) {
    const y = Math.round(region.top + span * (.18 + .66 * row / 24));
    let first = width, last = 0;
    for (let x = region.left; x < region.right; x++) {
      if (!region.distances[y * width + x]) continue;
      first = Math.min(first, x);
      last = x;
    }
    const section = last - first;
    if (section < .024 * width) continue;
    const origin = sign > 0 ? first : last;
    const walk = (fraction: number) => Math.round(origin + sign * fraction * section);
    if (walk(-.33) < 0 || walk(1.03) < 0 || walk(-.33) >= width || walk(1.03) >= width) continue;
    const samples = Array.from({ length: 109 }, (_, i) => {
      const column = walk(-.33 + 1.36 * i / 108);
      const values: number[] = [];
      for (let dy = -verticalRadius; dy <= verticalRadius; dy++) {
        const line = Math.max(0, Math.min(height - 1, y + dy));
        values.push(luma(data, (line * width + column) * 4));
      }
      return median(values);
    });
    const at = (fraction: number) => Math.round((fraction + .33) / 1.36 * 108);
    const from = at(.12), to = at(.61);
    let peak = from, lowest = Infinity;
    for (let i = from; i <= to; i++) {
      const value = (samples[i - 1] + 2 * samples[i] + samples[i + 1]) / 4;
      if (value >= lowest) continue;
      lowest = value;
      peak = i;
    }
    if (peak === from || peak === to) continue;
    const rear = median(samples.slice(at(-.25), at(-.05) + 1));
    const wall = median(samples.slice(at(.67), at(.94) + 1));
    const contrast = Math.min(rear, wall) - lowest;
    if (contrast < Math.max(14, .085 * Math.max(rear, wall))) continue;
    const seam = -.33 + 1.36 * peak / 108;
    const x = walk(seam + .33), radius = region.distances[y * width + x];
    if (radius < .009 * short) continue;
    rows.push({ y, x, center: walk(seam), width: section });
  }
  if (rows.length < 11 || rows[rows.length - 1].y - rows[0].y < .3 * span) return null;
  const middleY = median(rows.map(row => row.y));
  const middleX = median(rows.map(row => row.center));
  const lower = rows[0], higher = rows[rows.length - 1];
  const slope = (higher.center - lower.center) / (higher.y - lower.y);
  const errors = rows.map(({ y, center }) => Math.abs(center - middleX - slope * (y - middleY))).sort((a, b) => a - b);
  const residual = errors[Math.floor(.9 * (errors.length - 1))];
  if (residual > Math.max(2, .1 * median(rows.map(row => row.width)))) return null;
  // An end lip can cast a stronger shadow than the continuous side wall.
  const witness = rows[Math.floor(rows.length / 2)];
  const point: Point = [witness.x / (width - 1), witness.y / (height - 1)];
  return { point, rows: rows.length, residual };
}

interface CavityPhotoGeometry {
  mesh: Pick<CavityMesh, "vertices" | "faces">;
  ownerFaces: readonly number[];
  walls: CavityWallFaces;
}

interface CavitySidePhotoOptions extends CavityPhotoGeometry {
  side: Side;
  parity: "direct" | "reflected" | "unknown";
  host: CavityPhotoHost;
}

async function cavityPhotoPixels(dataUrl: string) {
  const image = new Image();
  image.src = dataUrl;
  await image.decode();
  const surface = document.createElement("canvas");
  const scale = Math.min(1, 720 / Math.max(image.naturalWidth, image.naturalHeight));
  surface.width = Math.round(image.naturalWidth * scale);
  surface.height = Math.round(image.naturalHeight * scale);
  const context = surface.getContext("2d", { willReadFrequently: true });
  if (!context || Math.min(surface.width, surface.height) < 120) return null;
  context.drawImage(image, 0, 0, surface.width, surface.height);
  return context.getImageData(0, 0, surface.width, surface.height);
}

/** A local shape fit cannot authenticate a reflection of a symmetric host. */
export async function findCavitySidePhotoEvidence(dataUrl: string, options: CavitySidePhotoOptions,
  verify?: VerifyCavitySource) {
  if (options.parity !== "direct") return null;
  const { registerCavitySidePhoto } = await import("./semanticReliefCavityPose");
  try {
    const photo = await cavityPhotoPixels(dataUrl);
    if (!photo) return null;
    const registered = registerCavitySidePhoto(photo, options.mesh, options.ownerFaces, options.walls, options.host, options.side);
    if (!registered) return null;
    const evidence = verifyCavitySideSeam(photo, registered.mask, options.side);
    if (!evidence) return null;
    if (verify && !await verify(dataUrl, cavitySourceProof(photo, registered.mask, evidence.point))) return null;
    return { ...evidence, fit: registered.fit };
  } catch {
    return null;
  }
}

export type VerifyCavitySource = (dataUrl: string, proof: {
  size: [number, number];
  mask: string;
  point: Point;
}) => Promise<boolean>;

function cavitySourceProof({ width, height }: Pixels, mask: ArrayLike<number>, point: Point) {
  const packed = new Uint8Array(Math.ceil(mask.length / 8));
  for (let i = 0; i < mask.length; i++) if (mask[i]) packed[i >> 3] |= 1 << (i & 7);
  let binary = "";
  for (const byte of packed) binary += String.fromCharCode(byte);
  return { size: [width, height] as [number, number], mask: btoa(binary), point };
}

export async function findCavityRearPhotoEvidence(dataUrl: string, options: CavityPhotoGeometry & { rearPoint: Point },
  verify: VerifyCavitySource) {
  const { registerCavityRearPhoto } = await import("./semanticReliefCavityPose");
  const photo = await cavityPhotoPixels(dataUrl).catch(() => null);
  if (!photo) return null;
  const mask = registerCavityRearPhoto(photo, options.mesh, options.ownerFaces, options.walls, options.rearPoint);
  if (!mask) return null;
  const { width, height } = photo;
  const region = cavityMaskInterior(mask, width, height);
  if (!region || region.count < .004 * mask.length || region.radius < .014 * Math.min(width, height)) return null;
  const point: Point = [(region.point % width + .5) / width, (Math.floor(region.point / width) + .5) / height];
  return await verify(dataUrl, cavitySourceProof(photo, region.distances, point)) ? { point } : null;
}
