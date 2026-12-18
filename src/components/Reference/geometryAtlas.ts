import type { GeometryPreviewGroup } from "./geometryPreview";
import type { VisibleRegions } from "./geometryEvidence";
import type { LockedView } from "./ReferenceViewport";

const SAMPLE_SIDE = 256;
// At this scale, a 3-cell interior can hold a compact single-digit badge.
const GUIDE_SIDE = 1024;
const MAX_MARKERS = 48;
const TIME_SLICE_MS = 8;

interface AtlasMarker {
  id: number;
  region: number;
  x: number;
  y: number;
  radius: number;
  font: number;
}

/** Distances to the edge of each visible region, in thirds of a sample cell. */
function distanceFromEdge(grid: Uint32Array, width: number, height: number) {
  const distance = new Uint16Array(grid.length);
  for (let y = 1; y < height - 1; y++) {
    for (let x = 1; x < width - 1; x++) {
      const i = y * width + x;
      const id = grid[i];
      if (!id || grid[i - 1] !== id || grid[i + 1] !== id ||
          grid[i - width] !== id || grid[i + width] !== id) continue;
      distance[i] = Math.min(
        distance[i - 1] + 3,
        distance[i - width] + 3,
        distance[i - width - 1] + 4,
        distance[i - width + 1] + 4,
      );
    }
  }
  for (let y = height - 2; y > 0; y--) {
    for (let x = width - 2; x > 0; x--) {
      const i = y * width + x;
      distance[i] = Math.min(
        distance[i],
        distance[i + 1] + 3,
        distance[i + width] + 3,
        distance[i + width - 1] + 4,
        distance[i + width + 1] + 4,
      );
    }
  }
  return distance;
}

// A single CYM label can run from an engine to distant panels via the hidden
// side. Withhold such masks instead of naming all faces from one visible island.
function largestIslands(grid: Uint32Array, width: number) {
  const remaining = grid.slice();
  const queue = new Uint32Array(grid.length);
  const largest = new Map<number, number>();
  const islandSize = new Uint32Array(grid.length);
  for (let i = 0; i < remaining.length; ++i) {
    const region = remaining[i];
    if (!region) continue;
    remaining[i] = 0;
    queue[0] = i;
    let count = 1;
    for (let j = 0; j < count; ++j) {
      const cell = queue[j];
      const x = cell % width;
      for (const n of [x ? cell - 1 : -1, x + 1 < width ? cell + 1 : -1, cell - width, cell + width]) {
        if (remaining[n] !== region) continue;
        remaining[n] = 0;
        queue[count++] = n;
      }
    }
    for (let j = 0; j < count; j++) islandSize[queue[j]] = count;
    largest.set(region, Math.max(count, largest.get(region) ?? 0));
  }
  return { largest, islandSize };
}

/** Number only regions with a visible interior large enough for a complete badge. */
export function geometryAtlasMarkers(
  grid: Uint32Array, width: number, height: number, cellSize: number,
): AtlasMarker[] {
  const { largest, islandSize } = largestIslands(grid, width);
  const distance = distanceFromEdge(grid, width, height);
  const regions = new Map<number, {
    region: number; count: number; sumX: number; sumY: number;
    best: number; depth: number; centerDistance: number;
  }>();
  for (let i = 0; i < grid.length; i++) {
    const region = grid[i];
    if (!region) continue;
    if (islandSize[i] !== largest.get(region)) distance[i] = 0;
    const x = i % width;
    const y = Math.floor(i / width);
    const entry = regions.get(region);
    if (!entry) {
      regions.set(region, {
        region, count: 1, sumX: x, sumY: y,
        best: i, depth: distance[i], centerDistance: Infinity,
      });
      continue;
    }
    entry.count++;
    entry.sumX += x;
    entry.sumY += y;
    entry.depth = Math.max(entry.depth, distance[i]);
  }
  for (let i = 0; i < grid.length; i++) {
    const entry = regions.get(grid[i]);
    if (!entry || distance[i] !== entry.depth) continue;
    const dx = i % width - entry.sumX / entry.count;
    const dy = Math.floor(i / width) - entry.sumY / entry.count;
    const centerDistance = dx * dx + dy * dy;
    if (centerDistance < entry.centerDistance) {
      entry.best = i;
      entry.centerDistance = centerDistance;
    }
  }
  const ranked = [...regions.values()].sort((a, b) => b.count - a.count || a.region - b.region);
  const markers: AtlasMarker[] = [];
  for (const { region, best, depth, count } of ranked) {
    // Allow small occlusions and raster fragments, but require one dominant footprint.
    if ((largest.get(region) ?? 0) < count * 0.85) continue;
    const id = markers.length + 1;
    // The chamfer metric can overestimate Euclidean distance by up to 5.5%.
    // Keep a little tinted surface visible around the outside of the badge.
    const available = depth * cellSize / 3.165 - 2;
    const regularRadius = id < 10 ? 12 : 14;
    const compactRadius = id < 10 ? 8.5 : 10;
    if (available < compactRadius) continue;
    const regular = available >= regularRadius;
    markers.push({
      id, region,
      x: (best % width + 0.5) / width,
      y: (Math.floor(best / width) + 0.5) / height,
      radius: regular ? regularRadius : compactRadius,
      font: regular ? 16 : 12,
    });
    if (markers.length === MAX_MARKERS) break;
  }
  return markers;
}

export function tint(id: number): [number, number, number, number] {
  // Successive IDs get widely separated hues, with alternating lightness.
  const hue = (id * 137.508 + 12) % 360 / 60;
  const chroma = id % 2 ? 0.7 : 0.62;
  const base = id % 2 ? 0.17 : 0.25;
  const middle = chroma * (1 - Math.abs(hue % 2 - 1));
  const rgb = [
    [chroma, middle, 0], [middle, chroma, 0], [0, chroma, middle],
    [0, middle, chroma], [middle, 0, chroma], [chroma, 0, middle],
  ][Math.floor(hue)];
  return [(rgb[0] + base) * 255, (rgb[1] + base) * 255, (rgb[2] + base) * 255, 158];
}

function checkActive(active: () => boolean) {
  if (!active()) throw new DOMException("Geometry atlas cancelled", "AbortError");
}

async function nextFrame(active: () => boolean) {
  checkActive(active);
  await new Promise<void>(resolve => {
    if (document.hidden) setTimeout(resolve, 0);
    else requestAnimationFrame(() => resolve());
  });
  checkActive(active);
  return performance.now();
}

export async function geometryAtlas(
  frame: Pick<LockedView, "image" | "pickFace">,
  groups: readonly GeometryPreviewGroup[],
  active: () => boolean,
): Promise<{ targetDataUrl: string; regionIds: number[]; byId: Map<number, string>; visible?: VisibleRegions }> {
  checkActive(active);
  const byId = new Map<number, string>();
  const regionIds: number[] = [];
  const empty = { targetDataUrl: frame.image, regionIds, byId };
  if (!groups.length) return empty;

  const image = new Image();
  image.src = frame.image;
  await image.decode();
  checkActive(active);

  const longest = Math.max(image.naturalWidth, image.naturalHeight);
  const side = GUIDE_SIDE;
  const width = Math.max(1, Math.round(image.naturalWidth * side / longest));
  const height = Math.max(1, Math.round(image.naturalHeight * side / longest));
  const columns = Math.max(1, Math.round(width * SAMPLE_SIDE / side));
  const rows = Math.max(1, Math.round(height * SAMPLE_SIDE / side));

  const regionByFace = new Map<number, number>();
  let lastPaint = performance.now();
  let facesIndexed = 0;
  for (const [index, group] of groups.entries()) {
    for (const face of group.faceIndices) {
      regionByFace.set(face, index + 1);
      if (++facesIndexed % 2048 === 0 && performance.now() - lastPaint > TIME_SLICE_MS)
        lastPaint = await nextFrame(active);
    }
  }
  const grid = new Uint32Array(columns * rows);
  const silhouette = new Uint8Array(grid.length);
  for (let y = 0; y < rows; y++) {
    const v = (y + 0.5) / rows;
    for (let x = 0; x < columns; x++) {
      const face = frame.pickFace([(x + 0.5) / columns, v]);
      if (face !== null) {
        silhouette[y * columns + x] = 1;
        grid[y * columns + x] = regionByFace.get(face) ?? 0;
      }
    }
    if (performance.now() - lastPaint > TIME_SLICE_MS)
      lastPaint = await nextFrame(active);
  }
  checkActive(active);

  const markers = geometryAtlasMarkers(grid, columns, rows, Math.min(width / columns, height / rows));
  if (!markers.length) return empty;
  const tints = new Map<number, ReturnType<typeof tint>>();
  for (const { id, region } of markers) {
    byId.set(id, groups[region - 1].id);
    regionIds.push(id);
    tints.set(region, tint(id));
  }

  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const mask = document.createElement("canvas");
  mask.width = columns;
  mask.height = rows;
  const context = canvas.getContext("2d");
  const maskContext = mask.getContext("2d");
  if (!context || !maskContext) throw Error("Could not render the geometry atlas");

  context.drawImage(image, 0, 0, width, height);
  const maskPixels = maskContext.createImageData(columns, rows);
  for (let i = 0; i < grid.length; i++) {
    const color = tints.get(grid[i]);
    if (color) maskPixels.data.set(color, i * 4);
  }
  maskContext.putImageData(maskPixels, 0, 0);
  context.imageSmoothingEnabled = false;
  context.drawImage(mask, 0, 0, width, height);
  context.textAlign = "center";
  context.textBaseline = "middle";
  context.strokeStyle = "#fff";
  context.lineWidth = 1;
  for (const { id, x, y, radius, font } of markers) {
    const cx = width * x;
    const cy = height * y;
    context.beginPath();
    context.arc(cx, cy, radius, 0, 2 * Math.PI);
    context.fillStyle = "#172332";
    context.fill();
    context.stroke();
    context.fillStyle = "#fff";
    context.font = `bold ${font}px system-ui, sans-serif`;
    context.fillText(String(id), cx, cy + 0.5);
  }
  checkActive(active);
  const ids = new Map(markers.map(m => [m.region, m.id]));
  const numbers = Uint8Array.from(grid, region => ids.get(region) ?? 0);
  return { targetDataUrl: canvas.toDataURL("image/png"), regionIds, byId,
    visible: { columns, silhouette, numbers } };
}
