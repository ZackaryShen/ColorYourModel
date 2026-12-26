mod projected;
pub use projected::ProjectionApplyError;

use petgraph::graph::UnGraph;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap, HashSet};

use crate::mesh::face_colors::mix_color;
use crate::mesh::history::{GradientContext, History, OpKind};
use crate::threemf::paint_groups::{label_stamp, GroupLayer, PaintGroups};

/// Bounding box for a mesh
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BoundingBox {
    pub min: [f32; 3],
    pub max: [f32; 3],
}

/// A segment (logical region) of the mesh
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Segment {
    pub id: u32,
    pub name: String,
    pub color: Option<[u8; 4]>,
    pub face_count: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub paint_group: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub paint_family: Option<String>,
}

/// One distinct colour currently present on the model, for the colour
/// panel's "used colours" section (issue #23). Never crosses IPC as-is:
/// the command layer maps it to a DTO with an extra `isDefault` flag.
#[derive(Debug, Clone, Copy)]
pub struct UsedColorEntry {
    pub color: [u8; 4],
    pub faces: u32,
    pub regions: u32,
}

/// Label offset separating manual segments from auto-segment labels.
/// Auto-segment uses labels 0..N; manual labels start at 100_000 so that
/// re-running auto_segment after manual work never collides.
/// Defined here (with `Segment`) and re-exported by `segment::manual`.
pub const MANUAL_SEGMENT_OFFSET: u32 = 100_000;

/// Number of colours in the frontend segment palette
/// (`src/utils/segmentPalette.ts`, pinned to this value by
/// `segmentPalette.test.ts`). The fuse's adjacency-aware label allocation
/// (`alloc_manual_label_in_class`) places each region on a colour slot of that
/// palette, so the two sides must agree; a drift shows up as adjacent regions
/// rendered in the same colour. The colour VALUES live on the TS side only —
/// labels are the authority, colour is derived output.
pub const SEGMENT_PALETTE_SIZE: u32 = 30;

/// Ceiling on a user-supplied region name, in characters (not bytes).
///
/// The panel row is one line; anything past this is already elided visually,
/// and an unbounded string crosses IPC on every segment rebuild.
pub const MAX_SEGMENT_NAME_CHARS: usize = 64;

/// Neutral mid grey applied to faces that have never been painted, and restored
/// by the eraser.
///
/// Iteration 21: this used to be pure white. Once the 3D canvas started
/// following the UI theme (`--bg-canvas` becomes #eef1f5 in light mode) a white
/// model became unreadable on the light canvas.
///
/// Contrast audit across all four canvas/shading combinations (WCAG relative
/// luminance; shaded values are computed in LINEAR space and re-encoded to sRGB,
/// which is what three.js actually does — skipping that step understates the
/// lit-surface brightness by ~40%):
///
/// | combination            | white #ffffff | grey #8a8a8a |
/// |------------------------|---------------|--------------|
/// | flat  + dark  #2a2a2a  | 14.35:1       | 4.16:1       |
/// | flat  + light #eef1f5  |  1.06:1  BAD  | 3.05:1       |
/// | shaded+ light lit face |  1.06:1  BAD  | 3.05:1       |
/// | shaded+ light shadow   |  2.05:1       | 6.09:1       |
/// | shaded+ dark  shadow   |  6.18:1       | 2.08:1       |
///
/// White fails twice (1.06:1 — the lit side of the model literally disappears
/// into the light canvas). Grey's worst case is 2.08:1 on a fully back-lit face
/// in dark mode, which is an intentionally dark region anyway, and in practice
/// the −5,−5,−5 fill light lifts most of those faces above the ambient floor.
/// Grey is therefore the better global compromise.
///
/// NOTE: this value is also what lands in an exported 3MF for untouched faces.
/// No code path treats "is white" as "is unpainted", so changing it is safe
/// (verified by grep over the whole backend, iteration 21).
pub const DEFAULT_FACE_COLOR: [u8; 4] = [138, 138, 138, 255];

/// The two adjacent ramp stops and the fraction of the second stop on a face.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct GradientSample {
    pub from: [u8; 4],
    pub to: [u8; 4],
    pub mix: u16,
    /// One-based index into the plate's ramp table. Zero marks old paint.
    pub ramp_id: u32,
}

impl GradientSample {
    pub fn rgba(self) -> [u8; 4] {
        let mix = u32::from(self.mix);
        let max = u32::from(u16::MAX);
        std::array::from_fn(|channel| {
            let from = u32::from(self.from[channel]);
            let to = u32::from(self.to[channel]);
            ((from * (max - mix) + to * mix + max / 2) / max) as u8
        })
    }
}

fn intern_gradient_ramp(ramps: &mut Vec<Vec<[u8; 4]>>, stops: &[[u8; 4]]) -> u32 {
    let index = ramps.iter().position(|ramp| ramp == stops).unwrap_or_else(|| {
        ramps.push(stops.to_vec());
        ramps.len() - 1
    });
    index as u32 + 1
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct TexturePaintBlend {
    pub base: [u8; 4],
    pub coverage: f32,
}

/// Sparse state underneath the displayed RGB. A native slot participates
/// in this delta only when a projection replaces its print assignment.
#[derive(Debug, Default, Clone, Copy, PartialEq)]
pub(crate) struct FaceUnderpaint {
    pub slot: u8,
    pub source: Option<([u8; 4], [u8; 4])>,
    pub blend: Option<TexturePaintBlend>,
}

/// Main mesh data structure holding geometry, colors, segmentation, and spatial indices
pub struct MeshModel {
    /// Faces currently printed via the RGB assignment table.
    pub projection_faces: HashSet<u32>,
    pub hidden_labels: std::collections::HashSet<u32>,
    pub source_path: Option<std::path::PathBuf>,
    pub source_plate_count: u32,
    pub(crate) authored_assembly: Option<crate::threemf::assembly_hints::AssemblyHints>,
    /// Source preset snapshot belongs to this model, never to a prior project.
    pub source_presets: Option<Result<crate::export::source_presets::SourcePresets, String>>,
    /// Effective one-based native material slot per face at import. Zero is unknown.
    pub source_material_slots: Vec<u8>,
    /// Original physical and mixed swatches, indexed by `slot - 1`.
    pub source_material_colors: Vec<Option<[u8; 4]>>,
    // Geometry
    pub vertices: Vec<[f32; 3]>,
    pub faces: Vec<[u32; 3]>,
    pub normals: Vec<[f32; 3]>,

    // Per-face RGBA colors
    pub face_colors: Vec<[u8; 4]>,
    pub gradient_faces: HashMap<u32, GradientSample>,
    pub(crate) gradient_ramps: Vec<Vec<[u8; 4]>>,
    /// Texture projects keep source face colours and a separate print mapping.
    pub texture_painting: bool,
    pub texture_state_dropped: bool,
    pub texture_slot_mapping: Option<crate::export::texture_mapping::TextureSlotMapping>,

    // Segmentation
    pub segment_labels: Vec<u32>,
    pub segments: HashMap<u32, Segment>,

    /// Issue #29 (governance acceptance round 3): paint provenance — which
    /// USER-chosen colour produced each painted face, and what the paint pass
    /// actually wrote there. `face -> (source, painted)`. The used-colours
    /// panel groups by `source` (the brush colour, not the blended result),
    /// and replace_paint_source only touches faces whose CURRENT colour still
    /// equals `painted` — so undo / overwrite / replace automatically retire
    /// stale entries instead of needing explicit invalidation.
    pub paint_sources: HashMap<u32, ([u8; 4], [u8; 4])>,
    /// Live texture dabs keep the actual underpaint and coverage for recolouring.
    pub(crate) texture_paint_blends: HashMap<u32, TexturePaintBlend>,

    /// User-supplied region names, keyed by segment label.
    ///
    /// `segments` is derived state — every label rewrite throws it away and
    /// rebuilds it from `segment_labels` — so a name stored on `Segment` would
    /// survive exactly until the next lasso stroke. It also would not survive
    /// the trip through the frontend: `appStore` re-projects segments into
    /// `{id, name, color, faceCount}` in three places, silently dropping any
    /// field added to the DTO. Keeping names in their own label-keyed table on
    /// the model is the only place both problems go away at once.
    ///
    /// Entries are deliberately **not** pruned when a label stops appearing in
    /// `segment_labels`. Undoing a lasso region removes its label; redoing it
    /// brings the same label back (labels are never recycled, see
    /// `next_manual_label`), and the user expects their name to come back with
    /// it. Auto labels are the exception and are purged by `run_segmentation` —
    /// a re-run renumbers regions from scratch, so keeping "Left arm" on label 3
    /// would reattach it to whatever the algorithm happens to call 3 next time.
    pub segment_names: HashMap<u32, String>,

    pub(crate) paint_groups: Option<PaintGroups>,
    pub(crate) paint_families: Option<PaintGroups>,

    /// Monotonic high-water mark for manual-segment label allocation.
    ///
    /// Both allocation sites used to derive the next label from
    /// `max(live labels) + 1`, which silently *recycles* numbers: a manual
    /// region that gets fully painted over (or undone) stops appearing in
    /// `segment_labels`, so the next allocation hands out the number it just
    /// vacated. `mesh::history` already documents the consequence — "after a
    /// manual region is undone the next one reuses the same label number, so a
    /// stale `prev_label` would not even be detectably wrong".
    ///
    /// Recycling turns any per-label side table into a resurrection hazard: a
    /// user-supplied name attached to label 100_001 would silently reattach
    /// itself to a brand-new, unrelated region that happened to be issued the
    /// same number. Handing out a fresh number every time costs nothing (u32
    /// exhaustion is unreachable) and makes label identity mean what every
    /// caller already assumes it means.
    pub next_manual_label: u32,

    // Unified undo/redo history covering every colour and label mutation:
    // brush strokes, fills, the eraser, and lasso regions all record here.
    // Sole source of truth for Ctrl+Z since S2. See `mesh::history`.
    pub history: History,

    // Spatial acceleration
    pub face_kdtree: kiddo::KdTree<f32, 3>,
    pub vertex_kdtree: kiddo::KdTree<f32, 3>,
    /// True when kiddo panicked while building the tree (mesh too degenerate
    /// even for the kd_point perturbation — e.g. thousands of bit-identical
    /// stacked faces). The queries below then fall back to exact linear scans:
    /// slower, but a pathological mesh must degrade, never crash the app
    /// (P0 2026-10-12 import crash acceptance: "无论如何，预期：不崩溃").
    pub face_kdtree_degraded: bool,
    pub vertex_kdtree_degraded: bool,
    pub face_adjacency: UnGraph<u32, ()>,
    vertex_incidence: std::sync::OnceLock<VertexIncidence>,

    // Metadata
    pub bbox: BoundingBox,
    pub unit: String,
}

struct VertexIncidence {
    offsets: Vec<usize>,
    faces: Vec<u32>,
}

impl VertexIncidence {
    fn new(mesh: &MeshModel) -> Self {
        fn vertices(face: &[u32; 3], count: usize) -> impl Iterator<Item = usize> + '_ {
            face.iter()
                .enumerate()
                .filter(move |(i, vertex)| {
                    (**vertex as usize) < count && !face[..*i].contains(vertex)
                })
                .map(|(_, &vertex)| vertex as usize)
        }
        let count = mesh.vertices.len();
        let mut offsets = vec![0; count + 1];
        for face in &mesh.faces {
            for vertex in vertices(face, count) {
                offsets[vertex + 1] += 1;
            }
        }
        for i in 1..offsets.len() {
            offsets[i] += offsets[i - 1];
        }
        let mut cursors = offsets.clone();
        let mut faces = vec![0; offsets[count]];
        for (i, face) in mesh.faces.iter().enumerate() {
            for vertex in vertices(face, count) {
                faces[cursors[vertex]] = i as u32;
                cursors[vertex] += 1;
            }
        }
        Self { offsets, faces }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TabInfo {
    pub id: u64,
    pub name: String,
    pub face_count: u32,
    pub dirty: bool,
}

/// Serializable mesh data for IPC transfer to frontend
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct MeshDataDto {
    #[serde(default)]
    pub tab_id: u64,
    #[serde(default)]
    pub tabs: Vec<TabInfo>,
    pub vertices: Vec<f32>,
    pub faces: Vec<u32>,
    pub face_colors: Vec<u8>,
    pub segment_labels: Vec<u32>,
    pub bbox: BoundingBox,
    pub face_count: u32,
    pub segments: Vec<Segment>,
    /// 1-based index of the plate this mesh came from. Always 1 today: P0
    /// imports the first plate of a multi-plate 3MF. Additive field — older
    /// payloads that predate 3MF import deserialize to the single-plate
    /// default instead of failing.
    #[serde(default = "one")]
    pub plate_index: u32,
    /// How many plates the source file declared. 1 for STL and single-plate
    /// 3MF; >1 tells the frontend it is looking at plate 1 of N.
    #[serde(default = "one")]
    pub plate_count: u32,
    /// What happened to a 3MF's optional engineering state:
    /// `"restored" | "absent" | "dropped"`. `None` for STL (no engineering
    /// concept) and for payloads written before this field existed. `dropped`
    /// means parts existed but were rejected and the UI must say so.
    #[serde(default)]
    pub engineering_state: Option<String>,
    /// True when a persisted undo history part existed but could not be
    /// decoded, so the model opened with an empty stack. Missing history (no
    /// part at all) is not a loss and stays `false`.
    #[serde(default)]
    pub history_dropped: bool,
    #[serde(default)]
    pub texture_painting: bool,
    #[serde(default)]
    pub can_undo: bool,
    #[serde(default)]
    pub can_redo: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub gradient_context: Option<GradientContext>,
    #[serde(default)]
    pub has_gradient_paint: bool,
    #[serde(default)]
    pub has_projection_paint: bool,
    #[serde(default)]
    pub import_warning: Option<String>,
}

/// serde default for the additive plate fields: a payload written before they
/// existed describes exactly one plate.
fn one() -> u32 {
    1
}

impl MeshModel {
    /// Create a new empty MeshModel
    pub fn new() -> Self {
        Self {
            projection_faces: HashSet::new(),
            hidden_labels: std::collections::HashSet::new(),
            source_path: None,
            source_plate_count: 1,
            authored_assembly: None,
            source_presets: None,
            source_material_slots: Vec::new(),
            source_material_colors: Vec::new(),
            vertices: Vec::new(),
            faces: Vec::new(),
            normals: Vec::new(),
            face_colors: Vec::new(),
            gradient_faces: HashMap::new(),
            gradient_ramps: Vec::new(),
            texture_painting: false,
            texture_state_dropped: false,
            texture_slot_mapping: None,
            paint_sources: HashMap::new(),
            texture_paint_blends: HashMap::new(),
            segment_labels: Vec::new(),
            segments: HashMap::new(),
            segment_names: HashMap::new(),
            paint_groups: None,
            paint_families: None,
            next_manual_label: MANUAL_SEGMENT_OFFSET,
            history: History::new(),
            face_kdtree: kiddo::KdTree::new(),
            vertex_kdtree: kiddo::KdTree::new(),
            face_kdtree_degraded: false,
            vertex_kdtree_degraded: false,
            face_adjacency: UnGraph::default(),
            vertex_incidence: std::sync::OnceLock::new(),
            bbox: BoundingBox {
                min: [0.0, 0.0, 0.0],
                max: [0.0, 0.0, 0.0],
            },
            unit: "millimeter".to_string(),
        }
    }

    pub(crate) fn tracks_projection_edits(&self) -> bool {
        !self.projection_faces.is_empty() || self.history.has_underpaint()
    }

    pub(crate) fn underpaint(&self, face: u32, native: bool) -> FaceUnderpaint {
        FaceUnderpaint {
            slot: if native {
                self.source_material_slots
                    .get(face as usize)
                    .copied()
                    .unwrap_or(0)
            } else {
                0
            },
            source: self.paint_sources.get(&face).copied(),
            blend: self.texture_paint_blends.get(&face).copied(),
        }
    }

    pub(crate) fn seek_edit(&mut self, depth: usize) -> Option<crate::mesh::history::JumpOutcome> {
        let Self {
            history,
            face_colors,
            segment_labels,
            gradient_faces,
            projection_faces,
            source_material_slots,
            paint_sources,
            texture_paint_blends,
            ..
        } = self;
        history.jump_to_full(
            depth,
            face_colors,
            segment_labels,
            gradient_faces,
            projection_faces,
            &mut |entry| {
                let Some(stored) = &mut entry.underpaint else {
                    return;
                };
                let native = entry.kind == OpKind::Projection;
                let mut next = Vec::new();
                for &(face, _) in &entry.colors {
                    let previous = FaceUnderpaint {
                        slot: if native {
                            source_material_slots
                                .get_mut(face as usize)
                                .map(|s| std::mem::replace(s, 0))
                                .unwrap_or(0)
                        } else {
                            0
                        },
                        source: paint_sources.remove(&face),
                        blend: texture_paint_blends.remove(&face),
                    };
                    if previous != FaceUnderpaint::default() {
                        next.push((face, previous));
                    }
                }
                next.shrink_to_fit();
                for (face, value) in std::mem::replace(stored, next) {
                    if native {
                        if let Some(slot) = source_material_slots.get_mut(face as usize) {
                            *slot = value.slot;
                        }
                    }
                    if let Some(source) = value.source {
                        paint_sources.insert(face, source);
                    }
                    if let Some(blend) = value.blend {
                        texture_paint_blends.insert(face, blend);
                    }
                }
            },
        )
    }

    /// Compute face centers for all triangles
    pub fn face_centers(&self) -> Vec<[f32; 3]> {
        self.faces
            .iter()
            .map(|face| {
                let v0 = self.vertices[face[0] as usize];
                let v1 = self.vertices[face[1] as usize];
                let v2 = self.vertices[face[2] as usize];
                [
                    (v0[0] + v1[0] + v2[0]) / 3.0,
                    (v0[1] + v1[1] + v2[1]) / 3.0,
                    (v0[2] + v1[2] + v2[2]) / 3.0,
                ]
            })
            .collect()
    }

    /// Compute the center of a specific face
    pub fn face_center(&self, face_idx: u32) -> [f32; 3] {
        let face = &self.faces[face_idx as usize];
        let v0 = self.vertices[face[0] as usize];
        let v1 = self.vertices[face[1] as usize];
        let v2 = self.vertices[face[2] as usize];
        [
            (v0[0] + v1[0] + v2[0]) / 3.0,
            (v0[1] + v1[1] + v2[1]) / 3.0,
            (v0[2] + v1[2] + v2[2]) / 3.0,
        ]
    }

    /// Unit normal of a face (right-hand rule over its 3 vertices).
    /// Returns `[0,0,0]` for degenerate triangles so callers can skip them.
    pub fn face_normal(&self, face_idx: u32) -> [f32; 3] {
        let face = &self.faces[face_idx as usize];
        let v0 = self.vertices[face[0] as usize];
        let v1 = self.vertices[face[1] as usize];
        let v2 = self.vertices[face[2] as usize];
        let a = [v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]];
        let b = [v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]];
        let n = [
            a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0],
        ];
        let len = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();
        if len < 1e-12 {
            return [0.0, 0.0, 0.0];
        }
        [n[0] / len, n[1] / len, n[2] / len]
    }

    /// kiddo's KdTree panics ("Too many items with the same position on one
    /// axis") whenever >BUCKET_SIZE points share an IDENTICAL coordinate on the
    /// split axis (chosen round-robin by depth, NOT by spread). That is exactly
    /// the case for meshes with many near-coplanar face centers / vertices —
    /// e.g. a UV sphere, where every triangle in a latitude ring shares the
    /// same Z. load_stl built such a tree on Sphere.stl and the app hard-crashed
    /// ("闪退") on import.
    ///
    /// We break exact ties by perturbing each inserted point with a tiny,
    /// deterministic, index-derived offset. The offset MUST stay above a few
    /// ulp of the coordinate or f32 rounding swallows it back to the original
    /// value: the fixed ±1e-4 window of the Sphere.stl fix is below 1 ulp for
    /// coordinates beyond ~1024 (ulp(1232) ≈ 1.2e-4), so the multi-model plate
    /// dzqb9_U1.stl (models placed at X≈1000+, thousands of flat-wall face
    /// centers sharing one exact X) re-hit the same panic (P0 2026-10-12). The
    /// spread therefore scales with |p| (2^-16 relative ≈ 0.002% ≈ 65k ulp at
    /// any magnitude) with an absolute floor of 1e-3 that covers coordinates
    /// at/near zero, where the relative term vanishes.
    ///
    /// This is candidate generation only — every radius query re-filters by
    /// true distance, and `faces_within_radius` widens its radius by the exact
    /// jitter bound, so results stay exact. Robust at ANY mesh resolution
    /// (unlike bumping BUCKET_SIZE, which a denser sphere would still exceed).
    pub(crate) fn kd_point(mut p: [f32; 3], salt: u64) -> [f32; 3] {
        let h = salt.wrapping_mul(0x9E37_79B9_7F4A_7C15);
        let fracs = [
            ((h & 0xFFFF) as f32) / 0xFFFF as f32 - 0.5,
            (((h >> 16) & 0xFFFF) as f32) / 0xFFFF as f32 - 0.5,
            (((h >> 32) & 0xFFFF) as f32) / 0xFFFF as f32 - 0.5,
        ];
        for (i, frac) in fracs.iter().enumerate() {
            let spread = p[i].abs() * 1.525_878_9e-5 + 1.0e-3; // |p|·2^-16 + 1e-3
            p[i] += frac * 2.0 * spread;
        }
        p
    }

    /// Build KD-Tree from face centers
    ///
    /// kiddo's construction can still panic on data too degenerate for
    /// `kd_point` to separate (e.g. tens of thousands of bit-identical stacked
    /// faces). That must surface as a degraded index + linear-scan queries, not
    /// as a crashing import — build under `catch_unwind` and mark the model.
    pub fn build_kdtree(&mut self) {
        let centers = self.face_centers();
        let built = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let mut tree = kiddo::KdTree::new();
            for (i, center) in centers.iter().enumerate() {
                tree.add(&Self::kd_point(*center, i as u64), i as u64);
            }
            tree
        }));
        match built {
            Ok(tree) => {
                self.face_kdtree = tree;
                self.face_kdtree_degraded = false;
            }
            Err(_) => {
                log::warn!(
                    "[model] face KD-tree build panicked (degenerate mesh, {} faces); \
                     falling back to exact linear scans",
                    centers.len()
                );
                self.face_kdtree = kiddo::KdTree::new();
                self.face_kdtree_degraded = true;
            }
        }
    }

    /// Build KD-Tree from raw vertices (for nearest-vertex snapping in manual seg)
    /// Same panic guard as `build_kdtree` — see there.
    pub fn build_vertex_kdtree(&mut self) {
        let built = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let mut tree = kiddo::KdTree::new();
            for (i, v) in self.vertices.iter().enumerate() {
                tree.add(&Self::kd_point(*v, i as u64), i as u64);
            }
            tree
        }));
        match built {
            Ok(tree) => {
                self.vertex_kdtree = tree;
                self.vertex_kdtree_degraded = false;
            }
            Err(_) => {
                log::warn!(
                    "[model] vertex KD-tree build panicked (degenerate mesh, {} verts); \
                     falling back to exact linear scans",
                    self.vertices.len()
                );
                self.vertex_kdtree = kiddo::KdTree::new();
                self.vertex_kdtree_degraded = true;
            }
        }
    }

    /// Nearest vertex to a point. Returns (vertex_index, squared_distance).
    /// Used by manual segmentation to snap clicked points to the mesh surface.
    pub fn nearest_vertex(&self, point: &[f32; 3]) -> Option<(u32, f32)> {
        if self.vertices.is_empty() {
            return None;
        }
        if self.vertex_kdtree_degraded {
            // Exact linear fallback (degenerate mesh whose tree build panicked).
            let mut best: Option<(u32, f32)> = None;
            for (i, v) in self.vertices.iter().enumerate() {
                let d = Self::squared_dist(point, v);
                if best.map_or(true, |(_, bd)| d < bd) {
                    best = Some((i as u32, d));
                }
            }
            return best;
        }
        // kiddo 4 `nearest_one` returns NearestNeighbour directly (not Option).
        // The distance is measured against the JITTERED stored point, so
        // recompute it against the true vertex — callers threshold on it.
        let nn = self
            .vertex_kdtree
            .nearest_one::<kiddo::SquaredEuclidean>(point);
        let vi = nn.item as usize;
        Some((vi as u32, Self::squared_dist(point, &self.vertices[vi])))
    }

    fn squared_dist(a: &[f32; 3], b: &[f32; 3]) -> f32 {
        let dx = a[0] - b[0];
        let dy = a[1] - b[1];
        let dz = a[2] - b[2];
        dx * dx + dy * dy + dz * dz
    }

    /// First face that contains the given vertex (for vertex→face mapping in
    /// geodesic path computation). Scans faces once; cheap for typical meshes.
    pub fn face_of_vertex(&self, vertex: u32) -> Option<u32> {
        self.faces_at_vertex(vertex).first().copied()
    }

    /// Incident face indices in their original order, indexed on first use.
    pub fn faces_at_vertex(&self, vertex: u32) -> &[u32] {
        let vertex = vertex as usize;
        if vertex >= self.vertices.len() {
            return &[];
        }
        let index = self
            .vertex_incidence
            .get_or_init(|| VertexIncidence::new(self));
        &index.faces[index.offsets[vertex]..index.offsets[vertex + 1]]
    }

    /// Build face adjacency graph using edge sharing
    pub fn build_adjacency(&mut self) {
        let t_edge_map = std::time::Instant::now();
        // Preserve input edge order so planar growth visits tied neighbours consistently.
        let mut edge_index = HashMap::new();
        let mut edge_faces = Vec::<Vec<u32>>::new();

        for (face_idx, face) in self.faces.iter().enumerate() {
            let edges = [
                (face[0].min(face[1]), face[0].max(face[1])),
                (face[1].min(face[2]), face[1].max(face[2])),
                (face[0].min(face[2]), face[0].max(face[2])),
            ];
            for edge in edges {
                let index = *edge_index.entry(edge).or_insert_with(|| {
                    edge_faces.push(Vec::new());
                    edge_faces.len() - 1
                });
                edge_faces[index].push(face_idx as u32);
            }
        }
        let t_edge_map_done = t_edge_map.elapsed();

        self.face_adjacency = UnGraph::new_undirected();
        let face_count = self.faces.len() as u32;
        let node_indices: Vec<_> = (0..face_count)
            .map(|i| self.face_adjacency.add_node(i))
            .collect();

        let mut edge_count = 0u32;
        let mut non_manifold = 0u32;
        // REFUTE P1 fix: connect EVERY pair of faces sharing an edge, including
        // non-manifold edges (faces.len() > 2). A surface graph that drops
        // non-manifold edges breaks geodesic paths and bounded flood-fill used by
        // manual closed-loop segmentation. Pairwise-connect all sharers.
        for faces in &edge_faces {
            if faces.len() >= 2 {
                for i in 0..faces.len() {
                    for j in (i + 1)..faces.len() {
                        self.face_adjacency.add_edge(
                            node_indices[faces[i] as usize],
                            node_indices[faces[j] as usize],
                            (),
                        );
                        edge_count += 1;
                    }
                }
                if faces.len() > 2 {
                    non_manifold += 1;
                }
            }
        }

        log::info!(
            "[build_adjacency] edge_map={:?} graph_build={:?} unique_edges={}, manifold_edges={}, non_manifold={}, graph_nodes={}, graph_edges={}",
            t_edge_map_done,
            t_edge_map.elapsed(),
            edge_faces.len(),
            edge_count,
            non_manifold,
            self.face_adjacency.node_count(),
            self.face_adjacency.edge_count()
        );
    }

    /// Compute face normals
    pub fn compute_normals(&mut self) {
        self.vertex_incidence.take();
        self.normals = self
            .faces
            .iter()
            .map(|face| {
                let v0 = self.vertices[face[0] as usize];
                let v1 = self.vertices[face[1] as usize];
                let v2 = self.vertices[face[2] as usize];
                let e1 = [v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]];
                let e2 = [v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]];
                let n = [
                    e1[1] * e2[2] - e1[2] * e2[1],
                    e1[2] * e2[0] - e1[0] * e2[2],
                    e1[0] * e2[1] - e1[1] * e2[0],
                ];
                let len = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();
                if len > 1e-10 {
                    [n[0] / len, n[1] / len, n[2] / len]
                } else {
                    [0.0, 0.0, 1.0]
                }
            })
            .collect();
    }

    /// Compute bounding box
    pub fn compute_bbox(&mut self) {
        if self.vertices.is_empty() {
            return;
        }
        let mut min = [f32::MAX; 3];
        let mut max = [f32::MIN; 3];
        for v in &self.vertices {
            for i in 0..3 {
                min[i] = min[i].min(v[i]);
                max[i] = max[i].max(v[i]);
            }
        }
        self.bbox = BoundingBox { min, max };
    }

    /// Initialize every face to `DEFAULT_FACE_COLOR` (neutral mid grey).
    pub fn init_default_colors(&mut self) {
        self.face_colors = vec![DEFAULT_FACE_COLOR; self.faces.len()];
        self.gradient_faces.clear();
        self.projection_faces.clear();
        if self.texture_painting {
            self.paint_sources.clear();
            self.texture_paint_blends.clear();
        }
    }

    pub(crate) fn active_group_layer(&self, layer: GroupLayer) -> Option<&PaintGroups> {
        let groups = layer.stored(self).as_ref()?;
        (self.segment_labels.len() == self.faces.len()
            && groups.matches_stamp(label_stamp(&self.segment_labels))).then_some(groups)
    }

    /// Rebuild `self.segments` (segment metadata) from current per-face labels.
    ///
    /// Single source of truth for segment naming/coloring, used by the
    /// segmentation commands and by manual-region undo so the metadata always
    /// reflects `segment_labels`.
    pub fn rebuild_segments(&mut self) {
        let mut label_counts: HashMap<u32, u32> = HashMap::new();
        for &label in &self.segment_labels {
            *label_counts.entry(label).or_insert(0) += 1;
        }
        let stamp = ((self.paint_groups.is_some() || self.paint_families.is_some())
            && self.segment_labels.len() == self.faces.len()).then(|| label_stamp(&self.segment_labels));
        let groups = self.paint_groups.as_ref().filter(|g| stamp.is_some_and(|s| g.matches_stamp(s)));
        let families = self.paint_families.as_ref().filter(|g| stamp.is_some_and(|s| g.matches_stamp(s)));
        let mut segments: Vec<Segment> = label_counts
            .iter()
            .map(|(&label, &count)| Segment {
                id: label,
                name: self
                    .segment_names
                    .get(&label)
                    .cloned()
                    .unwrap_or_else(|| Self::default_segment_name(label)),
                color: (label >= MANUAL_SEGMENT_OFFSET).then(|| Self::manual_label_color(label)),
                face_count: count,
                paint_group: groups.and_then(|groups| groups.name_for_label(label)).map(str::to_owned),
                paint_family: families.and_then(|groups| groups.name_for_label(label)).map(str::to_owned),
            })
            .collect();
        segments.sort_by_key(|s| s.id);
        self.segments = segments.iter().map(|s| (s.id, s.clone())).collect();
    }

    /// The name a region carries until the user gives it one.
    ///
    /// Manual labels are numbered from their namespace offset rather than their
    /// raw value, so the first hand-drawn region reads "Region 1" and not
    /// "Region 100001".
    pub fn default_segment_name(label: u32) -> String {
        let ordinal = if label >= MANUAL_SEGMENT_OFFSET {
            label - MANUAL_SEGMENT_OFFSET + 1
        } else {
            label + 1
        };
        format!("Region {}", ordinal)
    }

    /// Attach a user-supplied name to a region, or clear it back to the default.
    ///
    /// Rejects labels that are not currently on the mesh. A rename targeting a
    /// region that an undo just dissolved is a frontend bug, and silently
    /// creating an orphan entry would make it show up much later as a name
    /// appearing on an unrelated region.
    ///
    /// An empty (or whitespace-only) name removes the override instead of
    /// storing a blank row: a blank label in the panel is indistinguishable
    /// from a rendering failure, and "clear it back to Region N" is what the
    /// user means when they delete the text and press Enter.
    pub fn rename_segment(&mut self, label: u32, name: &str) -> Result<(), String> {
        if !self.segments.contains_key(&label) {
            return Err(format!("Segment {} does not exist", label));
        }
        let trimmed = name.trim();
        if trimmed.is_empty() {
            self.segment_names.remove(&label);
        } else {
            // Truncate on char boundaries — a byte slice would panic on the
            // first multi-byte character, and region names are the one place a
            // user is guaranteed to type CJK.
            let capped: String = trimmed.chars().take(MAX_SEGMENT_NAME_CHARS).collect();
            self.segment_names.insert(label, capped);
        }
        self.rebuild_segments();
        Ok(())
    }

    /// Reserve a manual-segment label that has never been issued for this mesh.
    ///
    /// Single allocation point for the manual namespace; `segment::manual` and
    /// `commands::segment` each used to carry their own copy of
    /// `max(MANUAL_SEGMENT_OFFSET, max_live_label + 1)`.
    ///
    /// The high-water mark alone is not sufficient: labels can also arrive from
    /// outside this allocator (a loaded project, a future importer), so the
    /// floor is taken against the live maximum as well. Whichever is larger
    /// wins, and the mark then advances past it — so the result is unique both
    /// against everything currently on the mesh and against everything this
    /// mesh has ever handed out.
    pub fn alloc_manual_label(&mut self) -> u32 {
        let live_max = self
            .segment_labels
            .iter()
            .copied()
            .filter(|&l| l >= MANUAL_SEGMENT_OFFSET)
            .max();
        let floor = match live_max {
            Some(m) => m.saturating_add(1),
            None => MANUAL_SEGMENT_OFFSET,
        };
        let label = floor.max(self.next_manual_label);
        self.next_manual_label = label.saturating_add(1);
        label
    }

    /// Like [`Self::alloc_manual_label`], but the label is chosen so that
    /// `label % palette_size == class`, i.e. the region lands on a specific
    /// colour slot of the frontend palette. The fuse uses this to greedily
    /// colour its region-adjacency graph so two touching regions never render
    /// in the same colour — with 80+ regions on a 15-colour palette and
    /// `label % palette_size` colouring, adjacent regions collided constantly
    /// and *looked* unsegmented ("很多都没有分出来").
    ///
    /// Uniqueness needs no exclusion set: the floor is above every live manual
    /// label and `next_manual_label` advances past each result, exactly like
    /// [`Self::alloc_manual_label`].
    ///
    /// `palette_size` must match `SEGMENT_PALETTE_SIZE` in
    /// `src/utils/segmentPalette.ts` (pinned to 30 by a vitest on the TS side
    /// and by `palette_size_is_pinned` here).
    pub fn alloc_manual_label_in_class(&mut self, class: u32, palette_size: u32) -> u32 {
        assert!(palette_size > 0, "palette_size must be positive");
        let class = class % palette_size;
        let live_max = self
            .segment_labels
            .iter()
            .copied()
            .filter(|&l| l >= MANUAL_SEGMENT_OFFSET)
            .max();
        let floor = match live_max {
            Some(m) => m.saturating_add(1),
            None => MANUAL_SEGMENT_OFFSET,
        }
        .max(self.next_manual_label);
        // First label >= floor aligned to `class` on the palette clock.
        let label = floor + (class + palette_size - floor % palette_size) % palette_size;
        self.next_manual_label = label.saturating_add(1);
        label
    }

    /// Deterministic per-label colour for manual segments.
    ///
    /// Derived from the label so a region keeps its colour across rebuilds
    /// without storing it. Three call sites (lasso finalize, segment brush,
    /// metadata rebuild) previously inlined this same hash; they must agree,
    /// because the brush writes it into `face_colors` while `rebuild_segments`
    /// reports it as `Segment.color`, and a mismatch shows up as a region whose
    /// swatch does not match the model.
    pub fn manual_label_color(label: u32) -> [u8; 4] {
        let seed = label.wrapping_mul(2654435761) >> 24;
        [
            ((seed * 73) % 200 + 55) as u8,
            ((seed * 151) % 200 + 55) as u8,
            ((seed * 223) % 200 + 55) as u8,
            255,
        ]
    }

    /// Absorb one or more regions into `target`. Returns how many faces moved.
    ///
    /// **Labels only — merging never repaints.** The tempting alternative is to
    /// flood the absorbed faces with the target's colour so the result "looks
    /// merged", but `face_colors` is the buffer the 3MF exporter reads: that
    /// version of merge would throw away the user's actual output to tidy up a
    /// grouping. The segment view already draws the whole merged region in one
    /// colour because it derives colour from the label, which is exactly the
    /// feedback the operation needs.
    ///
    /// Names of the absorbed regions are left in `segment_names` on purpose,
    /// matching the rule the rest of the table follows: undoing the merge
    /// brings those labels back to the same faces, and the user would not
    /// expect one undo to restore the region but not what they called it.
    pub fn merge_segments(&mut self, target: u32, others: &[u32]) -> Result<usize, String> {
        if !self.segments.contains_key(&target) {
            return Err(format!("Segment {} does not exist", target));
        }
        let sources: std::collections::HashSet<u32> =
            others.iter().copied().filter(|&l| l != target).collect();
        if sources.is_empty() {
            return Err("Merge needs at least one region other than the target".to_string());
        }
        if let Some(missing) = sources.iter().find(|l| !self.segments.contains_key(l)) {
            return Err(format!("Segment {} does not exist", missing));
        }

        let prev_labels: Vec<(u32, u32)> = self
            .segment_labels
            .iter()
            .enumerate()
            .filter(|(_, l)| sources.contains(l))
            .map(|(i, &l)| (i as u32, l))
            .collect();
        if prev_labels.is_empty() {
            return Ok(0);
        }

        self.history.record(OpKind::Merge, None, &[], &prev_labels);
        for &(face, _) in &prev_labels {
            self.segment_labels[face as usize] = target;
        }
        self.rebuild_segments();
        Ok(prev_labels.len())
    }

    /// Segment metadata as a list ordered by id.
    ///
    /// `segments` is a `HashMap`, so iterating it yields a different order on
    /// every call. Anything that crosses IPC must go through here: the frontend
    /// renders the region list straight from this vector and keys React rows by
    /// index in places, so an unstable order makes the panel reshuffle itself
    /// after every undo/redo even when nothing changed.
    pub fn sorted_segments(&self) -> Vec<Segment> {
        let mut segments: Vec<Segment> = self.segments.values().cloned().collect();
        segments.sort_by_key(|s| s.id);
        segments
    }

    /// One distinct colour currently on the model (issue #23): how many
    /// faces carry it and across how many regions. The alpha byte is part of
    /// the identity — paint always writes 255 today, so this is
    /// future-proofing, not behaviour. Deliberately NOT the export
    /// quantiser: two near-identical colours must stay two swatches.
    pub fn used_colors(&self) -> Vec<UsedColorEntry> {
        // Acceptance rounds 4+6: faces tracked as LIVE paint strokes are
        // counted by their SOURCE colour (the brush colour the user picked),
        // NOT the blended per-face result — a stroke made with one purple
        // reads as ONE purple in the list, however many blended variants the
        // falloff produced. Everything else (fills, unpainted faces) counts
        // by its literal colour as before.
        let mut tally: HashMap<[u8; 4], (u32, HashSet<u32>)> = HashMap::new();
        for (face, color) in self.face_colors.iter().enumerate() {
            let effective = match self.paint_sources.get(&(face as u32)) {
                Some((src, painted))
                    if color == painted && !self.gradient_faces.contains_key(&(face as u32)) =>
                {
                    *src
                }
                _ => *color,
            };
            let e = tally.entry(effective).or_insert((0, HashSet::new()));
            e.0 += 1;
            if let Some(label) = self.segment_labels.get(face) {
                e.1.insert(*label);
            }
        }
        let mut used: Vec<UsedColorEntry> = tally
            .into_iter()
            .map(|(color, (faces, regions))| UsedColorEntry {
                color,
                faces,
                regions: regions.len() as u32,
            })
            .collect();
        // Most faces first; ties broken by colour bytes so consecutive panel
        // refreshes never reshuffle the swatches.
        used.sort_by(|a, b| b.faces.cmp(&a.faces).then(a.color.cmp(&b.color)));
        used
    }

    /// Overwrite face colours, recording the previous values so the change can
    /// be undone.
    ///
    /// `updates` carries the *new* colour per face. Callers that derive the new
    /// colour from the old one (the brush blends against it) may read
    /// `face_colors` freely while building `updates`: nothing is written until
    /// the whole batch is recorded, so every read sees the pre-operation state.
    ///
    /// `stroke_id` groups the hundreds of IPC calls a single drag produces into
    /// one undo level. Pass `None` for one-shot operations.
    pub fn apply_paint(&mut self, stroke_id: Option<u64>, updates: &[(u32, [u8; 4])]) {
        self.record_paint_edit(
            OpKind::Paint,
            stroke_id,
            updates.iter().map(|&(face, _)| face),
        );
        for &(face, color) in updates {
            self.face_colors[face as usize] = color;
        }
    }

    pub fn apply_eraser(&mut self, stroke_id: Option<u64>, faces: &[u32]) {
        self.record_paint_edit_with_context(
            OpKind::Paint,
            stroke_id,
            faces.iter().copied(),
            None,
            true,
        );
        for &face in faces {
            self.face_colors[face as usize] = DEFAULT_FACE_COLOR;
        }
    }

    pub fn apply_gradient(&mut self, updates: &[(u32, GradientSample)], context: GradientContext) {
        if updates.is_empty() {
            return;
        }
        let ramp_id = intern_gradient_ramp(&mut self.gradient_ramps, &context.stops);
        self.record_paint_edit_with_context(
            context.kind(),
            None,
            updates.iter().map(|&(face, _)| face),
            Some(context),
            true,
        );
        for &(face, sample) in updates {
            self.face_colors[face as usize] = sample.rgba();
            self.gradient_faces.insert(face, GradientSample { ramp_id, ..sample });
        }
    }

    pub(crate) fn gradient_ramp(&self, ramp_id: u32) -> Option<&[[u8; 4]]> {
        let index = ramp_id.checked_sub(1)? as usize;
        self.gradient_ramps.get(index).map(Vec::as_slice)
    }

    /// Promote old samples while their full ramp still exists in the timeline.
    pub(crate) fn recover_gradient_ramps(&mut self) {
        let mut missing: HashSet<_> = self.gradient_faces.iter()
            .filter_map(|(&face, sample)| (sample.ramp_id == 0).then_some(face))
            .collect();
        for entry in self.history.applied_gradients() {
            if missing.is_empty() {
                break;
            }
            let mut faces = entry.colors.iter()
                .filter_map(|&(face, _)| missing.remove(&face).then_some(face));
            let Some(first) = faces.next() else { continue };
            if let Some(context) = &entry.gradient_context {
                let ramp_id = intern_gradient_ramp(&mut self.gradient_ramps, &context.stops);
                for face in std::iter::once(first).chain(faces) {
                    let sample = self.gradient_faces.get_mut(&face).unwrap();
                    if context.stops.windows(2).any(|pair| pair == [sample.from, sample.to]) {
                        sample.ramp_id = ramp_id;
                    }
                }
            } else {
                faces.for_each(drop);
            }
        }
    }

    /// Record a colour edit, including any gradient at each affected face.
    /// Lasso and segment brush also snapshot the labels they overwrite.
    pub fn record_paint_edit(
        &mut self,
        kind: OpKind,
        stroke_id: Option<u64>,
        faces: impl IntoIterator<Item = u32>,
    ) {
        self.record_paint_edit_with_context(kind, stroke_id, faces, None, false);
    }

    fn record_paint_edit_with_context(
        &mut self,
        kind: OpKind,
        stroke_id: Option<u64>,
        faces: impl IntoIterator<Item = u32>,
        gradient_context: Option<GradientContext>,
        remove_projection: bool,
    ) {
        let prev_colors: Vec<_> = faces
            .into_iter()
            .map(|face| (face, self.face_colors[face as usize]))
            .collect();
        let prev_labels: Vec<_> = if kind.touches_labels() {
            prev_colors
                .iter()
                .map(|&(face, _)| (face, self.segment_labels[face as usize]))
                .collect()
        } else {
            Vec::new()
        };
        let underpaint = self.tracks_projection_edits().then(|| {
            prev_colors
                .iter()
                .filter_map(|&(face, _)| {
                    let value = self.underpaint(face, false);
                    (value != FaceUnderpaint::default()).then_some((face, value))
                })
                .collect::<HashMap<_, _>>()
        });
        let prev_gradients: HashMap<_, _> = prev_colors
            .iter()
            .filter_map(|&(face, _)| {
                self.gradient_faces
                    .remove(&face)
                    .map(|sample| (face, sample))
            })
            .collect();
        if underpaint.is_some() && (remove_projection || kind.touches_labels()) {
            for &(face, _) in &prev_colors {
                self.paint_sources.remove(&face);
                self.texture_paint_blends.remove(&face);
            }
        }
        let mut toggles = HashSet::new();
        if remove_projection {
            for &(face, _) in &prev_colors {
                if self.projection_faces.remove(&face) {
                    toggles.insert(face);
                }
            }
        }
        self.history.record_face_state(
            kind,
            stroke_id,
            &prev_colors,
            &prev_labels,
            &prev_gradients,
            gradient_context,
            toggles,
            underpaint.as_ref(),
        );
    }

    /// Capture texture underpaint before making the dab visible in `face_colors`.
    pub(crate) fn texture_dab_blends(
        &self,
        source: [u8; 4],
        dabs: impl IntoIterator<Item = (u32, f32)>,
    ) -> Vec<(u32, TexturePaintBlend)> {
        let mut updates = Vec::new();
        for (face, strength) in dabs {
            if !self.texture_painting && !self.projection_faces.contains(&face) {
                continue;
            }
            let current = self.face_colors[face as usize];
            let strength = strength.clamp(0.0, 1.0);
            let mut blend = TexturePaintBlend {
                base: current,
                coverage: strength,
            };
            if self.paint_sources.get(&face) == Some(&(source, current)) {
                if let Some(previous) = self.texture_paint_blends.get(&face) {
                    // Another pass replaces this fraction of the uncovered underpaint.
                    blend.base = previous.base;
                    blend.coverage = previous.coverage + (1.0 - previous.coverage) * strength;
                }
            }
            updates.push((face, blend));
        }
        updates
    }

    pub(crate) fn recolour_texture_dab(&self, face: u32, target: [u8; 4]) -> [u8; 4] {
        self.texture_paint_blends
            .get(&face)
            .map_or(target, |blend| {
                mix_color(&blend.base, &target, blend.coverage)
            })
    }

    /// Record paint provenance for a committed batch (issue #29 governance):
    /// `Some(source)` = the user's brush colour for those faces; `None` =
    /// the faces left the tracked set (erased, or flattened to a plain colour
    /// by replace).
    pub fn record_paint_sources(&mut self, source: Option<[u8; 4]>, updates: &[(u32, [u8; 4])]) {
        for &(face, painted) in updates {
            match source {
                Some(src) => {
                    self.paint_sources.insert(face, (src, painted));
                }
                None => {
                    self.paint_sources.remove(&face);
                    self.texture_paint_blends.remove(&face);
                }
            }
        }
    }

    /// Live paint-source groups (issue #29 governance): user colour -> count
    /// of faces whose CURRENT colour still matches what that brush pass wrote.
    /// Entries whose faces were undone / repainted / replaced fail the colour
    /// check and silently drop out — no explicit invalidation needed.
    pub fn paint_source_groups(&self) -> Vec<([u8; 4], u32)> {
        let mut tally: HashMap<[u8; 4], u32> = HashMap::new();
        for (&face, &(source, painted)) in &self.paint_sources {
            if self.face_colors.get(face as usize) == Some(&painted)
                && !self.gradient_faces.contains_key(&face)
            {
                *tally.entry(source).or_insert(0) += 1;
            }
        }
        let mut out: Vec<([u8; 4], u32)> = tally.into_iter().collect();
        out.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
        out
    }

    /// Group live gradient faces by their authored colour stops. Older
    /// samples without provenance retain their saved adjacent pair.
    pub(crate) fn gradient_paint_groups(&self) -> BTreeMap<Vec<[u8; 4]>, Vec<u32>> {
        let mut groups = BTreeMap::<_, Vec<u32>>::new();
        let mut ramp_faces = BTreeMap::<_, Vec<u32>>::new();
        for (&face, sample) in &self.gradient_faces {
            if self.gradient_ramp(sample.ramp_id).is_some() {
                ramp_faces.entry(sample.ramp_id).or_default().push(face);
            } else {
                groups.entry(vec![sample.from, sample.to]).or_default().push(face);
            }
        }
        for (ramp_id, faces) in ramp_faces {
            let stops = self.gradient_ramp(ramp_id).expect("Live ramp was checked above");
            groups.entry(stops.to_vec()).or_default().extend(faces);
        }
        groups
    }

    /// Replace every live face painted with `from` by `to`, in ONE undo step.
    /// Surviving registry entries are re-keyed to (to, to): the group now
    /// reads as "painted with `to`". Returns the face count (0 = nothing
    /// live — no history entry, mirroring replace_face_color's contract).
    pub fn replace_paint_source(&mut self, from: [u8; 4], to: [u8; 4]) -> Vec<(u32, [u8; 4])> {
        let faces: Vec<u32> = self
            .paint_sources
            .iter()
            .filter(|(face, (source, painted))| {
                *source == from
                    && self.face_colors.get(**face as usize) == Some(painted)
                    && !self.gradient_faces.contains_key(*face)
            })
            .map(|(face, _)| *face)
            .collect();
        if faces.is_empty() {
            return Vec::new();
        }
        let updates: Vec<(u32, [u8; 4])> = faces.iter().map(|&f| (f, to)).collect();
        let blends = self.texture_dab_blends(to, faces.iter().map(|&face| (face, 1.0)));
        self.apply_paint(None, &updates);
        self.texture_paint_blends.extend(blends);
        self.record_paint_sources(Some(to), &updates);
        updates
    }

    /// Live faces painted with `source` (issue #29 governance, acceptance
    /// round 4): hover highlight over the 绘制颜色 swatches outlines exactly
    /// the faces whose current colour still matches what that brush pass
    /// wrote — the blended variants included, not just the nominal colour.
    pub fn paint_source_faces(&self, source: [u8; 4]) -> Vec<u32> {
        self.paint_sources
            .iter()
            .filter(|(face, (src, painted))| {
                *src == source
                    && self.face_colors.get(**face as usize) == Some(painted)
                    && !self.gradient_faces.contains_key(*face)
            })
            .map(|(face, _)| *face)
            .collect()
    }

    /// Overwrite one face's colour and segment label together, recording both.
    pub fn apply_segment_paint(
        &mut self,
        stroke_id: Option<u64>,
        face: u32,
        label: u32,
        color: [u8; 4],
    ) {
        let i = face as usize;
        self.record_paint_edit(OpKind::SegmentPaint, stroke_id, [face]);
        self.face_colors[i] = color;
        self.segment_labels[i] = label;
    }

    /// Convert to DTO for IPC transfer
    pub fn to_dto(&self) -> MeshDataDto {
        let vertices: Vec<f32> = self
            .vertices
            .iter()
            .flat_map(|v| v.iter().copied())
            .collect();
        let faces: Vec<u32> = self.faces.iter().flat_map(|f| f.iter().copied()).collect();
        let face_colors: Vec<u8> = self
            .face_colors
            .iter()
            .flat_map(|c| c.iter().copied())
            .collect();
        let segments = self.sorted_segments();

        MeshDataDto {
            tab_id: 0,
            tabs: Vec::new(),
            vertices,
            faces,
            face_colors,
            segment_labels: self.segment_labels.clone(),
            bbox: self.bbox.clone(),
            face_count: self.faces.len() as u32,
            segments,
            // `to_dto` alone always describes a single-plate model; the 3MF
            // branch in `commands::mesh::load_model` overwrites `plate_count`.
            plate_index: 1,
            plate_count: 1,
            // Engineering state is a 3MF concept; the command layer fills
            // these in for that branch.
            engineering_state: None,
            history_dropped: false,
            texture_painting: self.texture_painting,
            can_undo: self.history.can_undo(),
            can_redo: self.history.can_redo(),
            gradient_context: self.history.gradient_context().cloned(),
            has_gradient_paint: !self.gradient_faces.is_empty(),
            has_projection_paint: !self.projection_faces.is_empty(),
            import_warning: self.texture_state_dropped.then(|| "3mf-texture".into()),
        }
    }

    /// Query faces within a radius from a point using KD-Tree
    ///
    /// The stored centers carry the `kd_point` jitter, so the query radius is
    /// widened by the jitter's worst-case distance inflation (both endpoints
    /// perturbed) — every caller re-filters by true distance, and the widened
    /// candidate set guarantees no genuinely-in-radius face can be missed.
    /// On a degraded index (tree build panicked) this is an exact linear scan.
    pub fn faces_within_radius(&self, point: &[f32; 3], radius: f32) -> Vec<u32> {
        if self.face_kdtree_degraded {
            let r2 = radius * radius;
            let centers = self.face_centers();
            let mut out = Vec::new();
            for (i, c) in centers.iter().enumerate() {
                if Self::squared_dist(point, c) < r2 {
                    out.push(i as u32);
                }
            }
            return out;
        }
        let bbox_mag = self
            .bbox
            .min
            .iter()
            .chain(self.bbox.max.iter())
            .fold(0.0f32, |m, v| m.max(v.abs()));
        // Same constants as kd_point: |p|·2^-16 + 1e-3 per axis, both endpoints.
        let jitter_bound = bbox_mag * 1.525_878_9e-5 + 1.0e-3;
        let widened = radius + 2.0 * jitter_bound + 1.0e-6;
        let results = self
            .face_kdtree
            .within_unsorted::<kiddo::SquaredEuclidean>(point, widened * widened);
        results.iter().map(|item| item.item as u32).collect()
    }

    /// Account for the whole mesh when a paint query falls back to a linear scan.
    pub(crate) fn face_radius_scan_cost(&self) -> usize {
        if self.face_kdtree_degraded {
            self.faces.len()
        } else {
            0
        }
    }

    /// Face indices of the K nearest face centers to `point` (candidate set
    /// for the SDF cone casting). Exact linear top-K on a degraded index. The
    /// only consumer scans the whole set per ray, so ordering is unspecified.
    pub fn nearest_face_centers(&self, point: &[f32; 3], k: usize) -> Vec<u32> {
        let centers = self.face_centers();
        if centers.is_empty() || k == 0 {
            return Vec::new();
        }
        if self.face_kdtree_degraded {
            let mut scored: Vec<(f32, u32)> = centers
                .iter()
                .enumerate()
                .map(|(i, c)| (Self::squared_dist(point, c), i as u32))
                .collect();
            if k < scored.len() {
                scored.select_nth_unstable_by(k - 1, |a, b| a.0.partial_cmp(&b.0).unwrap());
                scored.truncate(k);
            }
            return scored.into_iter().map(|(_, i)| i).collect();
        }
        self.face_kdtree
            .nearest_n::<kiddo::SquaredEuclidean>(point, k)
            .iter()
            .map(|item| item.item as u32)
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Label allocation only reads `segment_labels`, so a bare model with a
    /// label buffer is a complete fixture — no geometry required.
    fn labelled(labels: &[u32]) -> MeshModel {
        let mut m = MeshModel::new();
        m.segment_labels = labels.to_vec();
        m
    }

    #[test]
    fn first_manual_label_is_the_namespace_offset() {
        let mut m = labelled(&[0, 0, 1, 1]);
        assert_eq!(m.alloc_manual_label(), MANUAL_SEGMENT_OFFSET);
    }

    #[test]
    fn manual_labels_are_handed_out_in_sequence() {
        let mut m = labelled(&[0; 4]);
        let a = m.alloc_manual_label();
        m.segment_labels[0] = a;
        let b = m.alloc_manual_label();
        assert_eq!((a, b), (MANUAL_SEGMENT_OFFSET, MANUAL_SEGMENT_OFFSET + 1));
    }

    /// The fuse's adjacency-aware allocation: each label must land on the
    /// requested colour slot (`label % palette_size == class`) and every call
    /// must hand out a fresh number even when the alignment skips candidates.
    #[test]
    fn class_aligned_labels_respect_the_palette_slot_and_stay_unique() {
        let mut m = labelled(&[0; 4]);
        // Alternating classes force the alignment to skip over slot-0
        // candidates between two slot-1 allocations.
        let a = m.alloc_manual_label_in_class(1, SEGMENT_PALETTE_SIZE);
        let b = m.alloc_manual_label_in_class(0, SEGMENT_PALETTE_SIZE);
        let c = m.alloc_manual_label_in_class(1, SEGMENT_PALETTE_SIZE);
        assert_eq!(a % SEGMENT_PALETTE_SIZE, 1);
        assert_eq!(b % SEGMENT_PALETTE_SIZE, 0);
        assert_eq!(c % SEGMENT_PALETTE_SIZE, 1);
        assert!(a >= MANUAL_SEGMENT_OFFSET && b > a && c > b);
        // Class is taken modulo the palette, so out-of-range requests clamp.
        let d = m.alloc_manual_label_in_class(37, SEGMENT_PALETTE_SIZE);
        assert_eq!(d % SEGMENT_PALETTE_SIZE, 37 % SEGMENT_PALETTE_SIZE);
    }

    /// Regression: the allocator used to be `max(live labels) + 1`, so a region
    /// that was undone or fully painted over released its number back into the
    /// pool and the next region was issued the *same* label. Any per-label side
    /// table (a user-supplied name, most obviously) would then reattach itself
    /// to an unrelated region. Retiring a label must not make it reusable.
    #[test]
    fn a_retired_manual_label_is_never_issued_again() {
        let mut m = labelled(&[0; 4]);
        let first = m.alloc_manual_label();
        m.segment_labels[0] = first;

        // The region is painted over: `first` no longer appears anywhere.
        m.segment_labels[0] = 0;
        assert!(!m.segment_labels.contains(&first));

        let second = m.alloc_manual_label();
        assert_ne!(
            second, first,
            "allocator recycled a retired label ({first}) — side tables keyed by \
             label would resurrect onto an unrelated region"
        );
    }

    /// The high-water mark is not the only constraint: labels can be present
    /// without this allocator having issued them (a loaded project, a future
    /// importer). The live maximum has to be respected too, or the "fresh"
    /// label would collide with an existing region.
    #[test]
    fn labels_from_outside_the_allocator_still_raise_the_floor() {
        let mut m = labelled(&[0, MANUAL_SEGMENT_OFFSET + 40]);
        assert_eq!(m.alloc_manual_label(), MANUAL_SEGMENT_OFFSET + 41);
    }

    /// The brush writes `manual_label_color` into `face_colors` while
    /// `rebuild_segments` reports it as `Segment.color`; if the two ever
    /// disagreed the region list swatch would not match the model.
    #[test]
    fn rebuilt_metadata_colour_matches_the_painted_colour() {
        let label = MANUAL_SEGMENT_OFFSET + 7;
        let mut m = labelled(&[0, label, label]);
        m.rebuild_segments();

        let seg = m.segments.get(&label).expect("manual segment present");
        assert_eq!(seg.color, Some(MeshModel::manual_label_color(label)));
        assert_eq!(seg.face_count, 2);
        // Auto labels stay uncoloured: the renderer derives their colour itself.
        assert_eq!(m.segments.get(&0).expect("auto segment").color, None);
    }

    #[test]
    fn a_named_region_reports_its_name_instead_of_the_default() {
        let mut m = labelled(&[0, 0, 1]);
        m.rebuild_segments();
        assert_eq!(m.segments[&1].name, "Region 2");

        m.rename_segment(1, "Left arm").unwrap();
        assert_eq!(m.segments[&1].name, "Left arm");
        assert_eq!(m.segments[&0].name, "Region 1", "siblings keep the default");
    }

    /// The name has to outlive the metadata it is displayed on: every lasso
    /// stroke throws `segments` away and rebuilds it from the labels.
    #[test]
    fn a_name_survives_a_metadata_rebuild() {
        let label = MANUAL_SEGMENT_OFFSET;
        let mut m = labelled(&[label, label, 0]);
        m.rebuild_segments();
        m.rename_segment(label, "Handle").unwrap();

        // Something else repaints part of the mesh and the metadata is rebuilt.
        m.segment_labels[2] = label;
        m.rebuild_segments();

        assert_eq!(m.segments[&label].name, "Handle");
        assert_eq!(m.segments[&label].face_count, 3);
    }

    /// Blank input means "I want the default back", not "store an empty row".
    #[test]
    fn clearing_a_name_restores_the_default() {
        let mut m = labelled(&[0, 0]);
        m.rebuild_segments();
        m.rename_segment(0, "Base").unwrap();
        m.rename_segment(0, "   ").unwrap();

        assert_eq!(m.segments[&0].name, "Region 1");
        assert!(m.segment_names.is_empty(), "no blank override left behind");
    }

    /// Renaming a region that is not on the mesh is a caller bug. Accepting it
    /// would park an orphan entry that resurfaces on a future region.
    #[test]
    fn renaming_a_region_that_does_not_exist_is_rejected() {
        let mut m = labelled(&[0, 0]);
        m.rebuild_segments();
        assert!(m.rename_segment(42, "Ghost").is_err());
        assert!(m.segment_names.is_empty());
    }

    /// The cap counts characters, not bytes — region names are exactly where a
    /// user types CJK, and slicing a `String` by byte index would panic.
    #[test]
    fn an_overlong_name_is_capped_on_a_character_boundary() {
        let mut m = labelled(&[0, 0]);
        m.rebuild_segments();
        let long = "左臂上部结构".repeat(40);
        m.rename_segment(0, &long).unwrap();

        let stored = &m.segments[&0].name;
        assert_eq!(stored.chars().count(), MAX_SEGMENT_NAME_CHARS);
        assert!(long.starts_with(stored.as_str()));
    }

    #[test]
    fn merging_moves_every_face_of_the_absorbed_regions() {
        let mut m = labelled(&[0, 1, 1, 2, 3]);
        m.face_colors = vec![DEFAULT_FACE_COLOR; 5];
        m.rebuild_segments();

        let moved = m.merge_segments(0, &[1, 2]).unwrap();

        assert_eq!(moved, 3);
        assert_eq!(m.segment_labels, vec![0, 0, 0, 0, 3]);
        assert_eq!(m.segments[&0].face_count, 4);
        assert!(!m.segments.contains_key(&1), "absorbed region is gone");
        assert!(m.segments.contains_key(&3), "untouched region survives");
    }

    /// The exporter reads `face_colors`, so a merge that "tidied up" the colour
    /// of the absorbed faces would be destroying the actual print output to fix
    /// a grouping. Segment view already shows the merge, because it colours by
    /// label.
    #[test]
    fn merging_leaves_the_paint_alone() {
        let mut m = labelled(&[0, 1, 1]);
        m.face_colors = vec![[10, 20, 30, 255], [200, 0, 0, 255], [0, 200, 0, 255]];
        m.rebuild_segments();

        m.merge_segments(0, &[1]).unwrap();

        assert_eq!(
            m.face_colors,
            vec![[10, 20, 30, 255], [200, 0, 0, 255], [0, 200, 0, 255]]
        );
    }

    #[test]
    fn a_merge_can_be_undone() {
        let mut m = labelled(&[0, 1, 1, 2]);
        m.face_colors = vec![DEFAULT_FACE_COLOR; 4];
        m.rebuild_segments();
        m.merge_segments(0, &[1]).unwrap();

        let MeshModel {
            history,
            face_colors,
            segment_labels,
            ..
        } = &mut m;
        let out = history.undo(face_colors, segment_labels).expect("undo");

        assert!(out.labels_changed);
        assert_eq!(m.segment_labels, vec![0, 1, 1, 2]);
    }

    /// Undo restores the labels, so the names they carry have to still be there
    /// when they come back.
    #[test]
    fn undoing_a_merge_brings_the_name_back_with_the_region() {
        let mut m = labelled(&[0, 1, 1]);
        m.face_colors = vec![DEFAULT_FACE_COLOR; 3];
        m.rebuild_segments();
        m.rename_segment(1, "Spout").unwrap();
        m.merge_segments(0, &[1]).unwrap();
        assert!(!m.segments.contains_key(&1));

        let MeshModel {
            history,
            face_colors,
            segment_labels,
            ..
        } = &mut m;
        history.undo(face_colors, segment_labels).expect("undo");
        m.rebuild_segments();

        assert_eq!(m.segments[&1].name, "Spout");
    }

    #[test]
    fn merging_rejects_regions_that_do_not_exist() {
        let mut m = labelled(&[0, 1]);
        m.rebuild_segments();

        assert!(m.merge_segments(9, &[1]).is_err(), "unknown target");
        assert!(m.merge_segments(0, &[9]).is_err(), "unknown source");
        assert!(m.merge_segments(0, &[0]).is_err(), "merging into itself");
        assert_eq!(
            m.segment_labels,
            vec![0, 1],
            "a rejected merge changes nothing"
        );
    }

    // ─── Used-colours panel (issue #23) ────────────────────────────────

    /// One entry per distinct colour, faces counted per colour, regions
    /// counted per colour across labels, most faces first. The default
    /// colour is its own entry — "not painted yet" must stay
    /// distinguishable from a painted white/grey.
    #[test]
    fn used_colors_counts_faces_and_regions_per_distinct_colour() {
        let mut m = labelled(&[1, 1, 2, 2, 1]);
        // The labelled fixture sets labels only; colour the 5 faces here.
        m.face_colors = vec![DEFAULT_FACE_COLOR; 5];
        m.face_colors[0] = [255, 0, 0, 255];
        m.face_colors[1] = [255, 0, 0, 255];
        m.face_colors[2] = [0, 255, 0, 255];
        m.face_colors[4] = [255, 0, 0, 255];
        // face 3 stays DEFAULT (grey) in label 2.

        let used = m.used_colors();
        assert_eq!(used.len(), 3, "red + green + default");

        // Most faces first: red 3 faces (one region — all of label 1),
        // then green and default at 1 face each.
        assert_eq!(used[0].color, [255, 0, 0, 255]);
        assert_eq!(used[0].faces, 3);
        assert_eq!(used[0].regions, 1);

        let green = used.iter().find(|e| e.color == [0, 255, 0, 255]).unwrap();
        assert_eq!(green.faces, 1);
        assert_eq!(green.regions, 1);

        let default = used
            .iter()
            .find(|e| e.color == DEFAULT_FACE_COLOR)
            .expect("the default colour is its own entry");
        assert_eq!(default.faces, 1);

        // Same colour spread over two regions counts two regions.
        m.face_colors[3] = [255, 0, 0, 255]; // label-2 face turns red too
        let used = m.used_colors();
        let red = used.iter().find(|e| e.color == [255, 0, 0, 255]).unwrap();
        assert_eq!(red.faces, 4);
        assert_eq!(red.regions, 2, "red now spans labels 1 and 2");
    }

    /// Ordering is deterministic: faces desc, ties broken by colour bytes so
    /// the panel does not reshuffle between refreshes.
    #[test]
    fn used_colors_ordering_is_deterministic_on_ties() {
        let mut m = labelled(&[0, 0, 0, 0]);
        m.face_colors = vec![DEFAULT_FACE_COLOR; 4];
        m.face_colors[0] = [10, 0, 0, 255];
        m.face_colors[1] = [20, 0, 0, 255];
        m.face_colors[2] = [10, 0, 0, 255];
        m.face_colors[3] = [20, 0, 0, 255];

        let used = m.used_colors();
        assert_eq!(used.len(), 2);
        assert_eq!(used[0].faces, 2);
        assert_eq!(used[1].faces, 2);
        assert!(
            used[0].color < used[1].color,
            "tie broken by colour bytes, always the same order"
        );
    }

    /// A fresh (never painted) model lists exactly one entry: the default.
    #[test]
    fn used_colors_on_a_fresh_model_is_only_the_default() {
        let mut m = labelled(&[0, 0]);
        m.face_colors = vec![DEFAULT_FACE_COLOR; 2];
        let used = m.used_colors();
        assert_eq!(used.len(), 1);
        assert_eq!(used[0].color, DEFAULT_FACE_COLOR);
        assert_eq!(used[0].faces, 2);
    }

    /// `plate_index`/`plate_count` were added additively for 3MF import. An
    /// older payload shape (no plate fields) must still deserialize, and a
    /// plain `to_dto` reports the single-plate defaults; only the 3MF branch
    /// in `commands::mesh::load_model` overwrites the count.
    #[test]
    fn dto_plate_fields_default_to_one_and_accept_old_payloads() {
        let legacy = serde_json::json!({
            "vertices": [],
            "faces": [],
            "faceColors": [],
            "segmentLabels": [],
            "bbox": { "min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0] },
            "faceCount": 0,
            "segments": [],
        });
        let dto: MeshDataDto =
            serde_json::from_value(legacy).expect("pre-3MF payload still deserializes");
        assert_eq!((dto.plate_index, dto.plate_count), (1, 1));

        let fresh = MeshModel::new().to_dto();
        assert_eq!((fresh.plate_index, fresh.plate_count), (1, 1));
    }

    /// The engineering report travels on the same DTO: optional camelCase
    /// fields (STL has no engineering concept, old payloads predate them) that
    /// the 3MF command branch fills in.
    #[test]
    fn dto_engineering_fields_are_optional_camel_case_and_default_to_none() {
        let legacy = serde_json::json!({
            "vertices": [],
            "faces": [],
            "faceColors": [],
            "segmentLabels": [],
            "bbox": { "min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0] },
            "faceCount": 0,
            "segments": [],
        });
        let legacy: MeshDataDto =
            serde_json::from_value(legacy).expect("pre-engineering payload still deserializes");
        assert_eq!(legacy.engineering_state, None);
        assert!(!legacy.history_dropped);

        let mut dto = MeshModel::new().to_dto();
        assert_eq!(dto.engineering_state, None, "STL has no engineering state");
        assert!(!dto.history_dropped);

        dto.engineering_state = Some("dropped".to_string());
        dto.history_dropped = true;
        let value = serde_json::to_value(&dto).expect("DTO is serialisable");
        assert_eq!(value["engineeringState"], "dropped");
        assert_eq!(value["historyDropped"], true);
        assert!(
            value.get("engineering_state").is_none(),
            "the wire form is camelCase"
        );
    }
}
