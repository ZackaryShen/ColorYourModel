import type { SemanticReliefRaster } from "./semanticReliefGeometry";

export const figureNames = {
  hair: ["头发", "Hair"],
  face: ["面部", "Face"],
  neck: ["颈部", "Neck"],
  torso: ["躯干皮肤", "Torso"],
  jacket: ["外衣", "Outer garment"],
  shirt: ["内衫", "Shirt"],
  pants: ["裤子", "Pants"],
  skirt: ["裙装", "Skirt"],
  arm: ["手臂", "Arm"],
  hand: ["手", "Hand"],
  leg: ["腿", "Leg"],
  foot: ["脚", "Foot"],
  footwear: ["鞋靴", "Footwear"],
  armor: ["护甲", "Armor"],
  accessory: ["配饰", "Accessory"],
  weapon: ["武器", "Weapon"],
  wing: ["翅膀", "Wing"],
  mount: ["坐骑", "Mount"],
  effect: ["特效", "Effect"],
  base: ["底座", "Base"],
} as const;
export type FigurePart = keyof typeof figureNames;
export type FigurePoint = { x: number; y: number; face: number };
export type FigureGuide = {
  points: FigurePoint[];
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

// A conflicting ID must remain a barrier, never win by JSON key order.
export function figureLabels(reply: unknown, count: number) {
  const labels = Array<FigurePart | null>(count).fill(null);
  const empty = { labels, conflicts: 0 };
  if (!reply || typeof reply !== "object") return empty;
  const { layout, evidence, regions } = reply as Record<string, unknown>;
  if (
    (layout !== "figure" && layout !== "fragments") ||
    !Array.isArray(evidence) ||
    new Set(
      evidence
        .filter((x) => typeof x === "string" && x.trim())
        .map((s) => s.trim()),
    ).size < 2 ||
    !regions ||
    typeof regions !== "object" ||
    Array.isArray(regions)
  )
    return empty;
  const claimed = new Set<number>();
  const conflicts = new Set<number>();
  for (const [part, ids] of Object.entries(regions)) {
    if (!Array.isArray(ids)) continue;
    for (const id of new Set(ids)) {
      if (!Number.isInteger(id) || id < 1 || id > count) continue;
      if (claimed.has(id)) conflicts.add(id);
      labels[id - 1] =
        claimed.has(id) ||
        !Object.prototype.hasOwnProperty.call(figureNames, part)
          ? null
          : (part as FigurePart);
      claimed.add(id);
    }
  }
  return { labels, conflicts: conflicts.size };
}
