import { childPicker } from "./childPicker";
import { Vector3 } from "three";
import { useAppStore } from "../../store/appStore";
import { PaintTool, type GradientHit, type MeshData, type SeedPoint } from "../../types/mesh";
import { extendSurface, patchGeometry } from "./brushBuffers";
import type { GradientPaintJob, GradientGesture } from "./gradientGesture";

// A second drag can be in progress or already queued when the first returns.
// Look only among each hit's children, never on a nearby shell.
type Parents = number[] | Uint32Array;
type LassoDraft = { points: { x: number; y: number; z: number }[]; faces: number[] };

export function remapPendingHits(mesh: MeshData, parents: Parents, hits: GradientHit[]) {
  if (!hits.length) return;
  const children = new Map<number, number[]>();
  for (const hit of hits) children.set(hit.faceId, [hit.faceId]);
  const first = mesh.faceCount - parents.length;
  parents.forEach((parent, index) => children.get(parent)?.push(first + index));
  const p = new Vector3();
  const pickers = new Map<number, ReturnType<typeof childPicker>>();
  for (const hit of hits) {
    const faces = children.get(hit.faceId);
    if (!faces || faces.length === 1) continue;
    let pick = pickers.get(hit.faceId);
    if (!pick) {
      pick = childPicker(faces, (tri, face) => {
        tri.a.fromArray(mesh.vertices, 3 * mesh.faces[3 * face]);
        tri.b.fromArray(mesh.vertices, 3 * mesh.faces[3 * face + 1]);
        tri.c.fromArray(mesh.vertices, 3 * mesh.faces[3 * face + 2]);
      });
      pickers.set(hit.faceId, pick);
    }
    hit.faceId = pick(p.fromArray(hit.point));
  }
}

// Keep the world-space position of each retained anchor. A selected region
// instead represents an entire face, so it inherits every child.
function remapDrafts(mesh: MeshData, parents: Parents, hits: GradientHit[], lasso?: LassoDraft) {
  const state = useAppStore.getState();
  const seeds = new Map<SeedPoint, GradientHit>();
  function remember(seed: SeedPoint) {
    if (seeds.has(seed)) return;
    const target: GradientHit = { faceId: seed.faceIndex, point: [seed.x, seed.y, seed.z] };
    seeds.set(seed, target);
    hits.push(target);
  }
  state.seedPoints.forEach(remember);
  state.suggestedSeeds.forEach(remember);
  state.planarRegions.forEach((r) => remember(r.seed));
  state.multiviewRegions.forEach((r) => remember(r.seed));
  const lassoOffset = hits.length;
  lasso?.points.forEach(({ x, y, z }, i) => hits.push({ faceId: lasso.faces[i], point: [x, y, z] }));
  remapPendingHits(mesh, parents, hits);
  lasso?.points.forEach((_, i) => {
    lasso.faces[i] = hits[lassoOffset + i].faceId;
  });

  const update = (seed: SeedPoint) => {
    const faceIndex = seeds.get(seed)!.faceId;
    return faceIndex === seed.faceIndex ? seed : { ...seed, faceIndex };
  };
  const changes: Partial<typeof state> = {};
  if (state.seedPoints.length) changes.seedPoints = state.seedPoints.map(update);
  if (state.suggestedSeeds.length) changes.suggestedSeeds = state.suggestedSeeds.map(update);
  if (!state.planarRegions.length && !state.multiviewRegions.length && !state.eyeRegions.length) return changes;

  // Children are contiguous within each parent in the native delta.
  const first = new Map<number, number>();
  for (let i = 0; i < parents.length; i++) if (parents[i] !== parents[i - 1]) first.set(parents[i], i);
  function expand(faces: number[]) {
    let result: number[] | undefined;
    for (const id of faces) {
      const start = first.get(id);
      if (start === undefined) continue;
      result ??= faces.slice();
      for (let i = start; parents[i] === id; i++) result.push(mesh.faceCount - parents.length + i);
    }
    return result ?? faces;
  }
  const region = <T extends { faceIndices: number[]; seed: SeedPoint }>(r: T) => {
    const faceIndices = expand(r.faceIndices);
    return { ...r, faceIndices, faceCount: faceIndices.length, seed: update(r.seed) };
  };
  changes.planarRegions = state.planarRegions.map(region);
  changes.multiviewRegions = state.multiviewRegions.map(region);
  changes.eyeRegions = state.eyeRegions.map((r) => ({ ...r, faceIndices: expand(r.faceIndices) }));
  return changes;
}

export function applyRefinedBrush(
  response: ArrayBuffer,
  pending: Iterable<GradientPaintJob | GradientHit>,
  live: GradientGesture | null,
  lasso?: LassoDraft
) {
  const state = useAppStore.getState();
  const previous = state.meshData;
  // See brush_patch in commands/paint.rs. Keep the original index buffer
  // immutable: the picking tree can still be reading it on the next drag.
  const [oldFaces, oldVertices, addedVertices, appended, count] = new Uint32Array(response, 0, 5);
  const childOffset = 20 + 12 * addedVertices;
  const colorOffset = childOffset + 28 * appended;
  const metadataOffset = colorOffset + 8 * count;
  if (
    !previous ||
    previous.tabId !== state.activeTabId ||
    previous.faceCount !== oldFaces ||
    previous.vertices.length !== oldVertices * 3 ||
    metadataOffset >= response.byteLength
  ) {
    throw new Error("Invalid gradient surface");
  }
  const [gradientContext, hasProjectionPaint] = JSON.parse(
    new TextDecoder().decode(new Uint8Array(response, metadataOffset))
  );
  if (!gradientContext || typeof hasProjectionPaint !== "boolean") throw new Error("Invalid gradient context");
  const faceCount = oldFaces + appended;
  const children = new Uint32Array(response, childOffset, appended * 7);
  const rows = new Uint32Array(response, colorOffset, count * 2);
  // Validate the entire delta before touching any reusable buffer.
  for (let i = 0; i < appended; i++) {
    if (children[i * 7] >= oldFaces) throw new Error("Invalid gradient parent");
    for (let j = 1; j <= 6; j++) {
      if (children[i * 7 + j] >= oldVertices + addedVertices) throw new Error("Invalid gradient vertex");
    }
  }
  const painted = new Uint32Array(count);
  for (let i = 0; i < count; i++) {
    const id = rows[i * 2];
    if (id >= faceCount) throw new Error("Invalid gradient face");
    painted[i] = id;
  }
  const { vertices, faces, segmentLabels, faceColors } = extendSurface(
    previous,
    faceCount,
    oldVertices + addedVertices
  );
  vertices.set(new Float32Array(response, 20, addedVertices * 3), oldVertices * 3);
  const parents = new Uint32Array(appended);
  const rgba = new Uint32Array(faceColors.buffer, faceColors.byteOffset, faceCount);
  const extra = new Map<number, number>();
  for (let i = 0; i < appended; i++) {
    const offset = i * 7,
      parent = children[offset],
      child = oldFaces + i;
    parents[i] = parent;
    for (let j = 0; j < 6; j++) {
      const index = children[offset + 1 + j];
      faces[3 * (j < 3 ? parent : child) + (j % 3)] = index;
    }
    const label = (segmentLabels[child] = segmentLabels[parent]);
    extra.set(label, (extra.get(label) ?? 0) + 1);
    rgba[child] = rgba[parent];
  }
  for (let i = 0; i < count; i++) rgba[painted[i]] = rows[i * 2 + 1];
  const segments = state.segments.map((segment) =>
    extra.has(segment.id) ? { ...segment, faceCount: segment.faceCount + extra.get(segment.id)! } : segment
  );
  const mesh: MeshData = {
    ...previous,
    faceCount,
    vertices,
    faces,
    segmentLabels,
    segments,
    faceColors,
    hasGradientPaint: true,
    hasProjectionPaint,
    gradientContext,
    canUndo: true,
    canRedo: false,
  };
  patchGeometry(previous, mesh, parents, painted);
  const hits = live ? [...live.points] : [];
  for (const job of pending) {
    if ("faceId" in job) hits.push(job);
    else if (job.tool === PaintTool.Brush) {
      for (const point of job.points) hits.push(point);
    } else hits.push(job.start, job.end);
  }
  const drafts = remapDrafts(mesh, parents, hits, lasso);
  // This is one paint action on the current plate. Keep its camera, tool,
  // visibility and queue ownership across the refinement.
  useAppStore.setState({
    ...drafts,
    meshData: mesh,
    tabs: state.tabs.map((tab) =>
      tab.id === mesh.tabId ? { ...tab, faceCount: mesh.faceCount, dirty: true } : tab
    ),
    segments: mesh.segments,
    gradientContext,
    hasGradientPaint: true,
    showSavedGradientGuide: false,
    paintSourceHoverFaces: null,
    pendingPaintResult: null,
    paintDirty: true,
    canUndo: true,
    canRedo: false,
    historyVersion: state.historyVersion + 1,
  });
  return count;
}
