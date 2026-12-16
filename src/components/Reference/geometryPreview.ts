import { gearNames } from "./motorcycleGear";
import type { BodyFit } from "./motorcycleSurfaces";
import type { SemanticCandidate } from "./semanticReference";

export interface GeometryPreviewGroup {
  id: string;
  name: string;
  faceIndices: number[];
  source: number | null;
  fitted?: boolean;
}

export interface GeometryPreview {
  groups: GeometryPreviewGroup[];
  split: number;
  pending: number;
}

interface FaceRange {
  firstFace: number;
  endFace: number;
}

interface GeometryRegion {
  key: string;
  name: string;
}

export function geometryPreview(
  items: readonly SemanticCandidate[],
  labels: readonly number[],
  ranges: readonly FaceRange[],
  zh: boolean,
  bodyFit?: BodyFit,
): GeometryPreview | null {
  if (!labels.length || !ranges.length) return null;
  const faceRegion = new Uint32Array(labels.length);
  const regions: GeometryRegion[] = [];
  let nextFace = 0;
  for (const [index, { firstFace, endFace }] of ranges.entries()) {
    // Original assembly ranges are contiguous and follow the editable face order.
    if (firstFace !== nextFace || !Number.isSafeInteger(endFace) ||
        endFace <= firstFace || endFace > labels.length) return null;
    const byLabel = new Map<number, number>();
    for (let face = firstFace; face < endFace; face++) {
      const label = labels[face];
      if (!Number.isInteger(label) || label < 0 || label > 0xffff_ffff) return null;
      let region = byLabel.get(label);
      if (region === undefined) {
        region = regions.length;
        byLabel.set(label, region);
        regions.push({
          key: `${firstFace}:${endFace}:${label}`,
          name: zh ? `部件 ${index + 1} · 几何区 ${byLabel.size}` : `Part ${index + 1} · Geometry region ${byLabel.size}`,
        });
      }
      faceRegion[face] = region;
    }
    nextFace = endFace;
  }
  if (nextFace !== labels.length) return null;

  const groups: GeometryPreviewGroup[] = [];
  const occupancy = new Uint8Array(labels.length);
  const candidateIds = new Set<string>();
  let split = 0;
  for (const [source, item] of items.entries()) {
    if (candidateIds.has(item.id)) return null;
    candidateIds.add(item.id);
    const seen = new Set<number>();
    const assigned = new Map<number, number[]>();
    const canSplit = item.accepted && item.kind === "part" && item.partIds.length > 0 &&
      !item.contour.length && !item.geometryRelief && !item.projection;
    for (const face of item.faceIndices) {
      if (!Number.isSafeInteger(face) || face < 0 || face >= labels.length ||
          seen.has(face) || (item.accepted && occupancy[face] === 2)) return null;
      seen.add(face);
      // Unchecked faces stay reserved even when they overlap a selected parent's faces.
      occupancy[face] = item.accepted ? 2 : Math.max(occupancy[face], 1);
      if (canSplit) {
        const region = faceRegion[face];
        const faces = assigned.get(region);
        if (faces) faces.push(face);
        else assigned.set(region, [face]);
      }
    }
    if (!item.accepted || !item.faceIndices.length) continue;
    if (assigned.size <= 1) {
      groups.push({ id: item.id, name: item.name, faceIndices: [...item.faceIndices], source });
      continue;
    }

    split++;
    for (const [index, faceIndices] of assigned) {
      const { key, name } = regions[index];
      groups.push({ id: `geometry:${key}:candidate:${item.id}`, name, faceIndices, source });
    }
  }

  const pending = new Map<number, number[]>();
  for (let face = 0; face < labels.length; face++) {
    if (occupancy[face]) continue;
    const region = faceRegion[face];
    const faces = pending.get(region);
    if (faces) faces.push(face);
    else pending.set(region, [face]);
  }
  for (const [index, faceIndices] of pending) {
    const { key, name } = regions[index];
    groups.push({ id: `geometry:${key}:pending`, name, faceIndices, source: null });
  }
  if (bodyFit) splitBody(groups, items, ranges, bodyFit, zh);
  if (new Set(groups.map(({ id }) => id)).size !== groups.length) return null;
  return { groups, split, pending: groups.filter(g => g.source === null && !g.fitted).length };
}

// Restrict fits to CYM groups. A broad light patch can be subdivided into
// covers, but decals, unchecked candidates and edited contours keep priority.
function splitBody(groups: GeometryPreviewGroup[], items: readonly SemanticCandidate[],
  ranges: readonly FaceRange[], fit: BodyFit, zh: boolean) {
  const requested = new Set(Object.values(fit).flat(2));
  const available = new Set<number>(), light = new Set<number>();
  for (const group of groups) {
    const source = group.source === null ? undefined : items[group.source];
    const target = !source || group.id !== source.id ? available : source.lightPanel && !source.contour.length ? light : null;
    if (target) for (const f of group.faceIndices) if (requested.has(f)) target.add(f);
  }
  const claimed = new Set<number>();
  const additions: GeometryPreviewGroup[] = [];
  const names = {
    saddle: ["座垫", "Saddle"], tank: ["油箱罩", "Tank cover"], panel: ["油箱侧板", "Tank side panel"],
    ...gearNames,
  };
  for (const key of Object.keys(names) as (keyof BodyFit)[]) {
    const pair = fit[key];
    if (pair?.length !== 2) continue;
    const halves = pair.map(faces => faces.filter(f => !claimed.has(f) &&
      (available.has(f) || ((key === "tank" || key === "panel") && light.has(f)))));
    const parts = halves.map(faces => ranges.findIndex(({firstFace,endFace}) =>
      faces.length > 0 && faces.every(f => f >= firstFace && f < endFace)));
    // Discard both sides when a competing detail takes more than a few seam triangles.
    if (parts.includes(-1) || parts[0] === parts[1] ||
        halves.some((faces,i) => faces.length < 0.95 * pair[i].length || new Set(faces).size !== faces.length)) continue;
    halves.forEach((faceIndices,i) => {
      for (const f of faceIndices) claimed.add(f);
      additions.push({
        id: `body:${key}:${parts[i]}`, faceIndices, fitted: true, source: null,
        name: names[key][zh ? 0 : 1] + (zh ? ` · 部件 ${parts[i]+1}` : ` · Part ${parts[i]+1}`),
      });
    });
  }
  for (let i = groups.length-1; i >= 0; i--) {
    const group = groups[i];
    if (!group.faceIndices.some(f => claimed.has(f))) continue;
    group.faceIndices = group.faceIndices.filter(f => !claimed.has(f));
    if (!group.faceIndices.length) groups.splice(i,1);
  }
  groups.push(...additions);
}
