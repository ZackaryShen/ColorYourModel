import { invoke } from "@tauri-apps/api/core";
import type { Point } from "./referenceGeometry";
import type { ReferenceView } from "./vision";
import type { SemanticCandidate } from "./semanticReference";

export interface PhotoMaterial {
  faceIndices: number[];
  oppositeFaces?: number[];
  rgb: [number, number, number];
  point: Point;
  light: boolean;
}

export async function readPhotoMaterials(tabId: number, revision: number, pixels: ImageData) {
  let transparent = false;
  for (let i = 3; i < pixels.data.length && !transparent; i += 4) transparent = pixels.data[i] < 128;
  if (!transparent) return [];
  const canvas = document.createElement("canvas");
  canvas.width = pixels.width;
  canvas.height = pixels.height;
  const context = canvas.getContext("2d");
  if (!context) return [];
  context.putImageData(pixels, 0, 0);
  return invoke<PhotoMaterial[]>("reference_photo_materials", {
    tabId,
    revision,
    image: canvas.toDataURL("image/png"),
  });
}

function nameForColor([r, g, b]: number[], light: boolean, zh: boolean) {
  if (light) return zh ? "浅色覆盖面" : "Light panel surfaces";
  const max = Math.max(r, g, b),
    span = max - Math.min(r, g, b);
  const hue = (6 + (max === r ? (g - b) / span : max === g ? 2 + (b - r) / span : 4 + (r - g) / span)) % 6;
  const index = Math.round(hue) % 6;
  return zh
    ? ["红色饰面", "黄色饰面", "绿色饰面", "青色饰面", "蓝色饰面", "紫色饰面"][index]
    : ["Red", "Yellow", "Green", "Cyan", "Blue", "Purple"][index] + " panel surfaces";
}

export function bindPhotoMaterials(
  candidates: SemanticCandidate[],
  patches: PhotoMaterial[],
  slot: number,
  parts: ReadonlyMap<number, number[]>,
  zh: boolean,
) {
  const reserved = new Set(
    candidates
      .filter((c) => c.kind !== "part" || c.contour.length || c.geometryRelief)
      .flatMap((c) => c.faceIndices),
  );
  const claimed = new Set([...reserved, ...patches.flatMap(patch => patch.faceIndices)]);
  const additions: SemanticCandidate[] = [];
  for (const patch of patches) {
    const faceIndices = patch.faceIndices.filter((id) => !reserved.has(id));
    if (!faceIndices.length) continue;
    const oppositeFaces = (patch.oppositeFaces ?? []).filter(id => !claimed.has(id));
    for (const id of oppositeFaces) claimed.add(id);
    const faces = new Set(faceIndices);
    additions.push({
      name: nameForColor(patch.rgb, patch.light, zh),
      id: "photo-material-" + additions.length,
      kind: "material",
      color: "#" + patch.rgb.map((v) => v.toString(16).padStart(2, "0")).join(""),
      evidence: { image: slot + 1, point: patch.point },
      partIds: [...parts].filter(([, ids]) => ids.some((id) => faces.has(id))).map(([id]) => id),
      faceIndices,
      oppositeFaces,
      contour: [],
      anchor: null,
      accepted: true,
      geometryRelief: true,
      subdividesWholeParts: true,
      lightPanel: patch.light,
    });
  }
  return [...candidates, ...additions];
}

// An oblique photo point verifies color, but it cannot locate a decal on a shared mesh by itself.
export function reviewObliqueDetails(candidates: SemanticCandidate[], views: readonly ReferenceView[]) {
  const parents = candidates.filter(c => c.accepted && c.kind === "part" && !c.contour.length);
  return candidates.map(c => {
    if (!c.accepted || !c.contour.length || c.geometryRelief || c.projection ||
        views[c.evidence.image - 1] !== "oblique") return c;
    const shared = c.partIds.length && parents.some(parent => c.partIds.every(id => parent.partIds.includes(id)));
    return shared ? { ...c, accepted: false } : c;
  });
}
