import amsPalette from "./amsPalette.json";

export interface TabInfo { id: number; name: string; faceCount: number; dirty: boolean; }

export interface BoundingBox {
  min: [number, number, number];
  max: [number, number, number];
}

export interface Segment {
  id: number;
  name: string;
  color: [number, number, number, number] | null;
  faceCount: number;
  paintGroup?: string;
  paintFamily?: string;
}

export type PaintGroupLayer = "assembly" | "family";

export function paintGroupName(segment: Segment, layer: PaintGroupLayer): string | undefined {
  return layer === "family" ? segment.paintFamily : segment.paintGroup;
}

export function paintGroupLayers(segments: Segment[]) {
  let assembly = false;
  let family = false;
  for (const segment of segments) {
    assembly ||= Boolean(segment.paintGroup);
    family ||= Boolean(segment.paintFamily);
    if (assembly && family) break;
  }
  return { assembly, family };
}

export function availablePaintGroupLayer(layers: ReturnType<typeof paintGroupLayers>, preferred: PaintGroupLayer): PaintGroupLayer {
  return layers[preferred] ? preferred : layers.family ? "family" : "assembly";
}

export interface MeshData {
  tabId?: number;
  tabs?: TabInfo[];
  vertices: number[] | Float32Array;
  faces: number[] | Uint32Array;
  faceColors: number[] | Uint8Array;
  segmentLabels: number[] | Uint32Array;
  bbox: BoundingBox;
  faceCount: number;
  segments: Segment[];
  /** 1-based plate this mesh came from (P0 always imports the first plate).
   *  Optional so fixtures/payloads written before 3MF import stay valid; callers
   *  treat an absent value as 1. */
  plateIndex?: number;
  /** Plates the source file declared; absent means 1 (STL / old payload). */
  plateCount?: number;
  /** What happened to a 3MF source's optional engineering state. `absent` is a
   *  plain import with no notice (the file never carried any); `dropped` means
   *  parts existed but were rejected, so the UI must tell the user their saved
   *  labels/colours were not restored. Absent for STL. */
  engineeringState?: "restored" | "absent" | "dropped";
  /** True when a persisted undo history part existed but could not be decoded
   *  (the model opens with an empty stack). A missing part stays false. */
  historyDropped?: boolean;
  texturePainting?: boolean;
  hasProjectionPaint?: boolean;
  canUndo?: boolean;
  canRedo?: boolean;
  gradientContext?: GradientPaintContext;
  hasGradientPaint?: boolean;
  importWarning?: "3mf-texture" | "gltf-texture";
}

export interface PaintResult {
  hasProjectionPaint?: boolean;
  updatedFaces: number[];
  updatedColors: number[][];
}

export enum PaintTool {
  View = "view",
  Fill = "fill",
  Brush = "brush",
  Spray = "spray",
  SmartBrush = "smart",
  Eyedropper = "picker",
  Eraser = "eraser",
  Segment = "segment",
  Lasso = "lasso",
  Seed = "seed",
}

export interface GradientHit {
  faceId: number;
  point: [number, number, number];
}

export interface GradientPaintContext {
  tool: PaintTool.Brush | PaintTool.Fill;
  stops: [number, number, number, number][];
  points: GradientHit[];
  radius: number;
  wholeRegion: boolean;
}

/// A user-placed seed for seeded watershed segmentation (iteration 50).
/// `point` is the snapped 3D position (model-local); `faceIndex` is the face the
/// raycaster hit, so the backend can re-snap exactly.
export interface SeedPoint {
  x: number;
  y: number;
  z: number;
  faceIndex: number;
}

/// Layer 1 planar-region detection result (`detect_planar_regions`). One entry
/// per detected continuous flat patch. `seed` is a representative interior face
/// that the UI drops into the ghost-suggestion set (same path as `recommend`),
/// `boundaryEdges` outlines the patch as 3D line segments (each `[[x,y,z],[x,y,z]]`).
export interface PlanarRegion {
  plane: [number, number, number, number];
  faceCount: number;
  seed: SeedPoint;
  boundaryEdges: number[][][];
  /** 该区域实际包含的面索引 — 融合层据此把区域规约成边级 cut/keep 投票。 */
  faceIndices: number[];
}

/// Layer 3 (MultiView 3→2→3) region detection result (`detect_multiview_regions`).
/// Same shape as `PlanarRegion` so the UI can reuse the ghost-seed path and the
/// boundary-outline renderer. One entry per multi-view-consensus cluster.
export interface MultiViewRegion {
  faceCount: number;
  seed: SeedPoint;
  boundaryEdges: number[][][];
  /** 该簇实际包含的面索引 — 融合层据此把区域规约成边级 cut/keep 投票。 */
  faceIndices: number[];
}

/// Layer 2 (cross-section / ray marching, docs/09) feature detection result
/// (`detect_cross_section_features`). A *visual-only* evidence overlay: each
/// entry is one feature cross-section (where the cross-sectional profile
/// changes sharply) carrying its actual 3D contour (`boundaryEdges`) plus a
/// generalized-winding-number inside/outside confidence. It is NOT a partition
/// seed (a slice is a plane, not a face) so it never feeds `seed_grow`.
export interface CrossSectionRegion {
  plane: number[];
  axis: number;
  position: number;
  areaMetric: number;
  winding: number;
  boundaryEdges: number[][][];
}

/// Eye-region semantic detection result (`detect_eye_regions`, src/segment/eye.rs,
/// docs/10). Given a user-lasso ROI (a set of face indices bounding an eye), the
/// backend classifies each ROI face into one of four semantic labels. `semantic`
/// is the Rust `EyeLabel` serialised with `rename_all = "camelCase"`, so the
/// values here are lowercase: "socket" | "eyelid" | "globe" | "sclera".
export type EyeSemantic = "socket" | "eyelid" | "globe" | "sclera";

/// One detected eye sub-region. `boundaryEdges` is a list of 3D line segments
/// `[[x,y,z],[x,y,z]]`, the same shape `BoundaryLines` consumes for the planar /
/// multiview / cross-section overlays — so the Viewport can reuse that renderer.
export interface EyeRegion {
  semantic: EyeSemantic;
  faceIndices: number[];
  boundaryEdges: number[][][];
  center: [number, number, number];
  confidence: number;
}

export interface SegmentResult {
  segments: Segment[];
  segmentLabels: number[];
  faceColors: number[];
}

export interface ManualPointResult {
  vertexIndex: number;
  faceId: number;
  snapped: [number, number, number];
}

/// Result of an undo/redo step from the unified backend history.
///
/// Two shapes, selected by `full` (backend `HistoryResult`, camelCased):
///   - `full === false` — colour-only patch: write `faces`+`colors` incrementally.
///   - `full === true`  — replace `segments`/`segmentLabels`/`faceColors` wholesale.
/// `canUndo`/`canRedo` let the toolbar converge even if a prior response dropped.
export interface HistoryResult {
  hasProjectionPaint?: boolean;
  applied: boolean;
  full: boolean;
  faces: number[];
  colors: number[];
  segments: Segment[] | null;
  segmentLabels: number[] | null;
  faceColors: number[] | null;
  canUndo: boolean;
  canRedo: boolean;
  gradientContext?: GradientPaintContext | null;
  hasGradientPaint?: boolean;
}

/// Stack state for enabling toolbar buttons on load / after a stroke.
export interface HistoryState {
  canUndo: boolean;
  canRedo: boolean;
  undoDepth: number;
  redoDepth: number;
  bytes: number;
}

// Issue #23: one row of the colour panel's "used colours" section.
export interface UsedColorEntry {
  color: [number, number, number, number];
  faces: number;
  regions: number;
  /** True for the never-painted default grey. */
  isDefault: boolean;
}

// History panel (issue #22) — mirrors the backend DTOs in commands/history.rs.
export type HistoryOpKind =
  | "paint"
  | "gradientBrush"
  | "gradientFill"
  | "projection"
  | "legacyGradientPaint"
  | "segmentPaint"
  | "region"
  | "merge"
  | "split"
  | "transform";

export interface HistoryEntryInfo {
  /** Stable wire key from OpKind::key() (backend commands/history.rs). */
  kind: HistoryOpKind;
  strokeId: number | null;
  faceCount: number;
  bytes: number;
}

export interface HistoryEntriesResult {
  /** Jump index of the live state (applied entry count; 0 = pristine). */
  current: number;
  maxDepth: number;
  bytes: number;
  /** Timeline entries, oldest first; depth k = the state after entries[k-1]. */
  entries: HistoryEntryInfo[];
}

export interface ColorEntry {
  name: string;
  color: [number, number, number];
}

// Default AMS palette, shared with legacy brush recovery.
export const AMS_PALETTE = amsPalette as ColorEntry[];
