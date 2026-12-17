import { unitNormal, type SemanticReliefRaster } from "./semanticReliefGeometry";
import extents from "./figureExtents.json";
import catalog from "./figureCatalog.json";

export type FigurePart = keyof typeof catalog;
const parts = Object.keys(catalog) as FigurePart[];
export const figureNames = Object.fromEntries(parts.map(key => [key, catalog[key].name])) as
  Record<FigurePart, string[]>;
export type FigurePoint = { x: number; y: number; face: number };
export type FigureGuide = {
  points: FigurePoint[];
  flat?: number[];
  span: number;
  towardCamera: number[];
};
export type FigureRegion = {
  part: FigurePart;
  faceIndices: number[];
  seeds: number[];
};

// A fixed raster makes ID placement independent of device pixel ratio and mesh density.
export const FIGURE_SIDE = 640;
const inset = 8;
export const spacing = 40;
export function figurePoints({
  firstHit,
  width,
  height,
}: SemanticReliefRaster) {
  const stride = width + 1;
  const summed = new Uint32Array(stride * (height + 1));
  for (let y = 0; y < height; y++) {
    let n = 0;
    for (let x = 0; x < width; x++) {
      const f = firstHit[y * width + x];
      if (f >= 0 && f !== 0xffffffff) n++;
      summed[(y + 1) * stride + x + 1] = n + summed[y * stride + x + 1];
    }
  }
  // An inset keeps labels off silhouette edges. Farthest-point sampling gives
  // small appendages a chance even next to a large torso or scenic base.
  const pixels: number[] = [];
  const diameter = inset * 2 + 1;
  for (let y = inset; y < height - inset; y++)
    for (let x = inset; x < width - inset; x++) {
      const a = (y - inset) * stride + x - inset,
        b = a + diameter * stride;
      if (
        summed[b + diameter] - summed[b] - summed[a + diameter] + summed[a] ===
        diameter ** 2
      )
        pixels.push(y * width + x);
    }
  const dist = new Float64Array(pixels.length).fill(Infinity),
    points: FigurePoint[] = [];
  let next = 0;
  while (pixels.length && points.length < 80 && dist[next] >= spacing ** 2) {
    const p = pixels[next],
      x = p % width,
      y = Math.floor(p / width);
    points.push({ x, y, face: firstHit[p] });
    next = 0;
    for (let j = 0; j < pixels.length; j++) {
      const q = pixels[j];
      dist[j] = Math.min(
        dist[j],
        ((q % width) - x) ** 2 + (Math.floor(q / width) - y) ** 2,
      );
      if (dist[j] > dist[next]) next = j;
    }
  }
  return points.sort(
    (a, b) =>
      Math.floor(a.y / spacing) - Math.floor(b.y / spacing) || a.x - b.x,
  );
}

export async function markFigure(image: string, points: FigurePoint[]) {
  const src = new Image();
  src.src = image;
  await src.decode();
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = FIGURE_SIDE;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw Error("Figure canvas unavailable");
  ctx.drawImage(src, 0, 0, FIGURE_SIDE, FIGURE_SIDE);
  ctx.font = "bold 13px Arial";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  points.forEach(({ x, y }, i) => {
    ctx.beginPath();
    ctx.arc(x, y, 10, 0, 2 * Math.PI);
    ctx.fillStyle = "#22e7ff";
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = "black";
    ctx.fillText(String(i + 1), x, y + 0.5);
  });
  return canvas.toDataURL("image/jpeg", 0.94);
}

export const figureLayerNames = {
  body: ["人物主体", "Body"],
  clothing: ["服装", "Clothing"],
  gear: ["装备", "Gear"],
  wing: ["翅膀", "Wing"],
  mount: ["坐骑", "Mount"],
  effect: ["特效", "Effects"],
  base: ["底座", "Base"],
} as const;

type Layer = keyof typeof figureLayerNames;
export const layerOf = Object.fromEntries(parts.map(key => [key, catalog[key].layer])) as
  Record<FigurePart, Layer>;

export const zoneNames = {
  head: ["头部", "Head"], neck: ["颈部", "Neck"], torso: ["躯干", "Torso"],
  waist: ["腰部", "Waist"], arm: ["上肢", "Arm"], hand: ["手部", "Hand"],
  leg: ["下肢", "Leg"], foot: ["足部", "Foot"],
} as const;
export type FigureZone = keyof typeof zoneNames;

export const traitNames = {
  chibi: ["Q 版", "Chibi"], exaggerated: ["夸张比例", "Exaggerated"],
  simplified: ["简化造型", "Simplified"], partialArmor: ["局部装甲", "Partial armor"],
  fullArmor: ["全身装甲", "Full armor"],
} as const;

export type FigureScope = "auto" | "whole" | keyof typeof extents;

// Providers sometimes echo the complete [id,x,y] input. Accept that only if
// both coordinates match the marker. Never interpret coordinates as extra IDs.
export function unpackFigureReply(
  reply: unknown, points: FigurePoint[], scope: FigureScope = "auto",
  geometry?: { bottom: number[]; flat?: number[] },
) {
  const raw = (reply ?? {}) as Record<string, unknown>;
  const ids = (values: unknown) => Array.isArray(values) ? values.map(entry => {
    if (!Array.isArray(entry)) return entry;
    const [id, x, y] = entry;
    const point = Number.isInteger(id) && points[id - 1];
    return entry.length === 3 && point && point.x === x && point.y === y ? id : null;
  }) : [];
  const table = (value: unknown) => Object.fromEntries(Object.entries(value ?? {})
    .map(([key, values]) => [key, ids(values)]));
  const cutSurfaces = ids(raw.cutSurfaces).filter(id =>
    !geometry?.flat || geometry.bottom.includes(id) || geometry.flat.includes(id));
  // A verified bottom cut still needs a growth barrier if the model abstains
  // on extent. It does not tell us which anatomical sites remain.
  const confirmed = geometry && cutSurfaces.some(id => geometry.bottom.includes(id));
  const extent = scope !== "auto" ? scope :
    confirmed && (raw.extent === "unknown" || !raw.extent) ? "partial" : raw.extent;
  return {
    ...raw, extent,
    layers: table(raw.layers), zones: table(raw.zones), regions: table(raw.regions),
    sealed: ids(raw.sealed), cutSurfaces, paintOnly: ids(raw.paintOnly),
  };
}

// Test the local surface inside the marker radius, not the silhouette below it.
// Opposite samples tolerate one side being hidden along a narrow flat rim.
export function flatMarkers(
  mesh: Parameters<typeof unitNormal>[0], points: FigurePoint[], raster: SemanticReliefRaster,
) {
  return points.flatMap(({ x, y, face }, i) => {
    const n = unitNormal(mesh, face);
    if (!n) return [];
    const center = y * raster.width + x;
    const coplanar = (offset: number) => {
      const id = raster.firstHit[center + offset];
      if (id < 0 || id >= mesh.faces.length / 3) return false;
      const m = unitNormal(mesh, id);
      return m && Math.abs(n[0]*m[0] + n[1]*m[1] + n[2]*m[2]) >= Math.cos(Math.PI / 180);
    };
    const radius = inset / 2;
    return [radius, radius * raster.width].every(step => coplanar(step) || coplanar(-step)) ? [i + 1] : [];
  });
}

// Check the physical bottom plane in model space, independent of the camera.
// A low pixel in a front view often belongs to a curved sleeve, not a cap.
export function bottomMarkers(
  mesh: { vertices: ArrayLike<number>; faces: ArrayLike<number> },
  points: FigurePoint[], up: number[], spacingWorld: number,
) {
  const v = mesh.vertices;
  const height = (i: number) => v[i] * up[0] + v[i + 1] * up[1] + v[i + 2] * up[2];
  let low = Infinity, high = -Infinity;
  for (let i = 0; i < v.length; i += 3) {
    const h = height(i);
    low = Math.min(low, h);
    high = Math.max(high, h);
  }
  // A thousandth of one marker pitch tolerates floating-point transform noise.
  const limit = low + spacingWorld * 0.001;
  if (high <= limit) return [];
  return points.flatMap(({ face }, i) =>
    [0, 1, 2].every(c => height(3 * mesh.faces[3 * face + c]) <= limit) ? [i + 1] : []);
}

function markerIds(input: unknown, count: number) {
  return new Set<number>(Array.isArray(input)
    ? input.filter(id => Number.isInteger(id) && id >= 1 && id <= count)
    : []);
}

// A conflicting ID must remain a barrier, never win by JSON key order.
function readClaims(input: unknown, count: number) {
  const claims = new Map<number, string>();
  const conflicts = new Set<number>();
  if (input && typeof input === "object" && !Array.isArray(input)) {
    for (const [part, ids] of Object.entries(input)) {
      if (!Array.isArray(ids)) continue;
      for (const id of markerIds(ids, count)) {
        if (claims.has(id)) conflicts.add(id);
        claims.set(id, part);
      }
    }
  }
  return { claims, conflicts };
}

function known<T extends object>(table: T, key: string | undefined): key is keyof T & string {
  return key !== undefined && Object.prototype.hasOwnProperty.call(table, key);
}

type Extent = keyof typeof extents | null;

function withinExtent(extent: Extent, part: FigurePart) {
  const zones = catalog[part].zones;
  if (!extent || !zones.length || !extents[extent].zones.length) return true;
  const allowed: string[] = extents[extent].zones;
  return zones.some(zone => zone === "*" || allowed.includes(zone));
}

function verifiedClaims<T extends Record<string, unknown>>(
  reply: unknown, count: number, field: "layers" | "regions", names: T,
) {
  const result = (reply ?? {}) as Record<string, unknown>;
  const { layout, evidence } = result;
  const supported = (layout === "figure" || layout === "fragments") &&
    Array.isArray(evidence) &&
    new Set(evidence.filter(x => typeof x === "string").map(s => s.trim()).filter(Boolean)).size >= 2;
  const { claims, conflicts } = readClaims(supported ? result[field] : null, count);
  // Detached pieces on one plate may represent different parts of the body.
  const extent = layout === "figure" && typeof result.extent === "string" &&
    known(extents, result.extent) ? result.extent : null;
  const cuts = markerIds(supported ? result.cutSurfaces : null, count);
  const labels = Array<(keyof T & string) | null>(count).fill(null);
  for (const [id, key] of claims) {
    if (known(names, key) && !conflicts.has(id) && !cuts.has(id)) labels[id - 1] = key;
  }
  return { labels, conflicts: conflicts.size, extent, cuts: cuts.size };
}

export function directFigureLabels(reply: unknown, count: number) {
  const result = verifiedClaims(reply, count, "regions", figureNames);
  for (const [i, part] of result.labels.entries()) {
    if (part && !withinExtent(result.extent, part)) {
      result.labels[i] = null;
      result.conflicts++;
    }
  }
  return { ...result, review: new Set<number>(), paintOnly: 0 };
}

export function figureLayers(reply: unknown, count: number) {
  const claims = verifiedClaims(reply, count, "layers", figureLayerNames);
  const { labels: layers, extent, cuts } = claims;
  let conflicts = claims.conflicts;
  const allowed: string[] = extent ? extents[extent].zones : [];
  const raw = (reply ?? {}) as Record<string, unknown>;
  const zones = readClaims(raw.zones, count);
  const sealed = markerIds(raw.sealed, count);
  const traits = Object.keys(traitNames).filter(key =>
    Array.isArray(raw.traits) && raw.traits.includes(key)) as (keyof typeof traitNames)[];
  // A costume can cover only one limb. Never propagate a style tag to other dots.
  const dots = layers.map((layer, i) => {
    if (!layer || known(figureNames, layer)) return null;
    const site = zones.claims.get(i + 1);
    const zone = !zones.conflicts.has(i + 1) && known(zoneNames, site) ? site : null;
    if (zone && allowed.length && !allowed.includes(zone)) {
      conflicts++;
      return null;
    }
    return { layer, zone, sealed: sealed.has(i + 1) };
  });
  return { layers, refine: { dots, traits, extent }, conflicts, cuts };
}

export function figureLabels(plan: ReturnType<typeof figureLayers>, detail?: unknown) {
  const raw = (detail ?? {}) as Record<string, unknown>;
  const { claims, conflicts } = readClaims(raw.regions, plan.layers.length);
  const markings = markerIds(raw.paintOnly, plan.layers.length);
  const review = new Set<number>();
  let rejected = plan.conflicts, paintOnly = 0;
  const labels = plan.layers.map((layer, i): FigurePart | null => {
    if (!layer) return null;
    if (known(figureNames, layer)) return layer;
    const hint = plan.refine.dots[i];
    if (!hint) return null;
    if (markings.has(i + 1)) {
      paintOnly++;
      return null;
    }
    const child = claims.get(i + 1);
    if (!child) return null;
    if (conflicts.has(i + 1) || !known(figureNames, child) || known(figureLayerNames, child)) {
      rejected++;
      return null;
    }
    const part = catalog[child];
    const sites: string[] = part.zones;
    const sameSite = !!hint.zone && sites.includes(hint.zone);
    const sameLayer = layerOf[child] === layer;
    // An opaque faceplate cannot seed a hidden face. A local site, unlike a
    // generic accessory, can support a competing surface for manual review.
    const incompatibleSite = hint.zone && !sameSite && !sites.includes("*");
    const allowed = hint.sealed
      ? (!hint.zone || hint.zone === "head") && "sealed" in part && part.sealed
      : !incompatibleSite && (sameLayer || sameSite);
    if (!allowed || !withinExtent(plan.refine.extent, child)) {
      rejected++;
      return null;
    }
    if (!sameLayer || part.size === "fine") review.add(i + 1);
    return child;
  });
  return { labels, conflicts: rejected, review, paintOnly, extent: plan.refine.extent, cuts: plan.cuts };
}
