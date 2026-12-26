//! `undo` / `redo` commands over the unified backend history.
//!
//! These replaced three separate frontend-driven mechanisms (a full-snapshot
//! stack in the store, a `restore_face_colors` command and a `manual_region_undo`
//! command), all removed in S2. The frontend no longer owns any part of the
//! timeline; it sends a keystroke and receives a patch.

use serde::{Deserialize, Serialize};
use tauri::State;

use crate::commands::mesh::AppState;
use crate::mesh::history::GradientContext;
use crate::mesh::model::Segment;

// In the binary format a colour delta costs 8 bytes per changed face.
// Full labels + RGBA cost 8 bytes per model face and rebuild the inspector.
fn full_history_patch(total: usize, changed: usize, labels_changed: bool, binary: bool) -> bool {
    labels_changed || (!binary && changed > (total / 4).clamp(50_000, 250_000))
}

#[test]
fn wide_brush_undo_stays_incremental_on_large_meshes() {
    assert!(!full_history_patch(1_879_325, 78_130, false, false));
    assert!(full_history_patch(80_000, 78_130, false, false));
    for binary in [false, true] {
        assert!(full_history_patch(1_879_325, 1, true, binary));
    }
    assert!(!full_history_patch(1_879_325, 250_001, false, true));
    assert!(!full_history_patch(1_879_325, 1_879_325, false, true));
}

/// The result of an undo or redo.
///
/// Two shapes in one struct, selected by `full`:
///
/// - `full == false` — colour-only patch. `faces` + `colors` carry the delta;
///   the frontend writes them into the existing buffer.
/// - `full == true` — the frontend must replace `segments`, `segmentLabels` and
///   `faceColors` wholesale.
///
/// The full form is mandatory whenever labels moved. The segment view memoises
/// on the mesh-data object identity, so patching labels in place would restore
/// the data correctly and then fail to repaint anything.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HistoryResult {
    /// `false` when the stack was empty and nothing happened.
    pub applied: bool,
    /// Which of the two payload shapes below is populated.
    pub full: bool,

    /// Incremental form: faces whose colour changed.
    pub faces: Vec<u32>,
    /// Incremental form: flat RGBA, four bytes per entry in `faces`.
    pub colors: Vec<u8>,

    /// Full form: rebuilt segment metadata.
    pub segments: Option<Vec<Segment>>,
    /// Full form: every per-face label.
    pub segment_labels: Option<Vec<u32>>,
    /// Full form: every per-face colour, flat RGBA.
    pub face_colors: Option<Vec<u8>>,

    pub can_undo: bool,
    pub can_redo: bool,
    /// Omitted for ordinary steps, null when seeking removed the last gesture.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub gradient_context: Option<Option<GradientContext>>,
    pub has_gradient_paint: bool,
    pub has_projection_paint: bool,
}

impl HistoryResult {
    /// Nothing to undo or redo. Still reports the stack state so the toolbar
    /// buttons converge even if a previous response was dropped.
    fn empty(can_undo: bool, can_redo: bool) -> Self {
        Self {
            applied: false,
            full: false,
            faces: Vec::new(),
            colors: Vec::new(),
            segments: None,
            segment_labels: None,
            face_colors: None,
            can_undo,
            can_redo,
            gradient_context: None,
            has_gradient_paint: false,
            has_projection_paint: false,
        }
    }
}

fn flatten(colors: &[[u8; 4]]) -> Vec<u8> {
    colors.iter().flat_map(|c| c.iter().copied()).collect()
}

/// `Direction::Undo` and `Direction::Redo` differ only in which stack they pop,
/// so the whole body is shared.
#[derive(Debug, Clone, Copy)]
enum Direction {
    Undo,
    Redo,
}

fn step(
    tab_id: u64,
    state: State<AppState>,
    dir: Direction,
    binary: bool,
) -> Result<HistoryResult, String> {
    let mut mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_mut().ok_or("No mesh loaded")?;

    let current = mesh.history.undo_depth();
    let target = match dir {
        Direction::Undo => current.saturating_sub(1),
        Direction::Redo => current.saturating_add(1),
    };
    let outcome = mesh.seek_edit(target);

    let Some(outcome) = outcome else {
        return Ok(HistoryResult::empty(
            mesh.history.can_undo(),
            mesh.history.can_redo(),
        ));
    };

    let result = history_result(
        mesh,
        match dir {
            Direction::Undo => "undo",
            Direction::Redo => "redo",
        },
        outcome.kind,
        outcome.faces,
        outcome.colors,
        outcome.labels_changed,
        outcome.kind.is_gradient(),
        binary,
    );
    mesh_guard.commit_if(result.applied);
    Ok(result)
}

/// Assemble the wire result for a timeline move. Undo, redo and jump differ
/// only in WHICH entries were applied — the payload semantics are shared:
/// `labels_changed` recomputes segment metadata, and past
/// the [`full_history_patch`] threshold the whole-buffer form wins on IPC cost.
fn history_result(
    mesh: &mut crate::mesh::model::MeshModel,
    what: &str,
    kind: crate::mesh::history::OpKind,
    faces: Vec<u32>,
    colors: Vec<[u8; 4]>,
    labels_changed: bool,
    restore_gradient_context: bool,
    binary: bool,
) -> HistoryResult {
    if faces.iter().any(|face| {
        mesh.gradient_faces
            .get(face)
            .is_some_and(|sample| sample.ramp_id == 0)
    }) {
        mesh.recover_gradient_ramps();
    }
    let full = full_history_patch(mesh.faces.len(), faces.len(), labels_changed, binary);

    if labels_changed {
        // Segment metadata is derived from labels, so it has to be recomputed
        // before it is sent. A region whose faces all reverted disappears here.
        mesh.rebuild_segments();
    }

    log::info!(
        "[cmd:history] {} kind={:?} faces={} labels_changed={} full={}",
        what,
        kind,
        faces.len(),
        labels_changed,
        full
    );

    HistoryResult {
        applied: true,
        full,
        faces: if full { Vec::new() } else { faces },
        colors: if full { Vec::new() } else { flatten(&colors) },
        segments: full.then(|| mesh.sorted_segments()),
        segment_labels: full.then(|| mesh.segment_labels.clone()),
        face_colors: full.then(|| flatten(&mesh.face_colors)),
        can_undo: mesh.history.can_undo(),
        can_redo: mesh.history.can_redo(),
        gradient_context: restore_gradient_context
            .then(|| mesh.history.gradient_context().cloned()),
        has_gradient_paint: !mesh.gradient_faces.is_empty(),
        has_projection_paint: !mesh.projection_faces.is_empty(),
    }
}

// Interleave no JSON numbers with geometry. Existing clients still receive
// the original object when they omit the binary capability.
fn history_response(
    mut result: HistoryResult,
    binary: Option<bool>,
) -> Result<tauri::ipc::Response, String> {
    use tauri::ipc::{InvokeResponseBody, Response};
    if !binary.unwrap_or(false) || !result.applied {
        let json = serde_json::to_string(&result).map_err(|e| e.to_string())?;
        return Ok(Response::new(InvokeResponseBody::Json(json)));
    }
    let (ids, rgba) = if result.full {
        (
            result.segment_labels.take().unwrap_or_default(),
            result.face_colors.take().unwrap_or_default(),
        )
    } else {
        (
            std::mem::take(&mut result.faces),
            std::mem::take(&mut result.colors),
        )
    };
    debug_assert_eq!(ids.len() * 4, rgba.len());
    let metadata = serde_json::to_vec(&result).map_err(|e| e.to_string())?;
    let mut bytes = Vec::with_capacity(8 + ids.len() * 8 + metadata.len());
    bytes.extend_from_slice(b"CYH1");
    bytes.extend_from_slice(&(ids.len() as u32).to_le_bytes());
    for id in ids {
        bytes.extend_from_slice(&id.to_le_bytes());
    }
    bytes.extend_from_slice(&rgba);
    bytes.extend_from_slice(&metadata);
    Ok(Response::new(bytes))
}

#[test]
fn history_buffers_roundtrip_full_and_incremental_shapes() {
    use tauri::ipc::{InvokeResponseBody, IpcResponse};
    for full in [true, false] {
        let mut r = HistoryResult::empty(false, true);
        r.applied = true;
        r.full = full;
        r.gradient_context = Some(None);
        if full {
            r.segments = Some(Vec::new());
            r.segment_labels = Some(vec![0, 9]);
            r.face_colors = Some(vec![1, 2, 3, 4, 5, 6, 7, 8]);
        } else {
            r.faces = vec![0, 9];
            r.colors = vec![1, 2, 3, 4, 5, 6, 7, 8];
        }
        assert!(matches!(
            history_response(r.clone(), None).unwrap().body().unwrap(),
            InvokeResponseBody::Json(_)
        ));
        let InvokeResponseBody::Raw(bytes) =
            history_response(r, Some(true)).unwrap().body().unwrap()
        else {
            panic!()
        };
        assert_eq!(&bytes[..4], b"CYH1");
        assert_eq!(&bytes[4..16], &[2, 0, 0, 0, 0, 0, 0, 0, 9, 0, 0, 0]);
        assert_eq!(&bytes[16..24], &[1, 2, 3, 4, 5, 6, 7, 8]);
        let metadata: serde_json::Value = serde_json::from_slice(&bytes[24..]).unwrap();
        assert_eq!(metadata["full"], full);
        assert_eq!(metadata["canRedo"], true);
        assert_eq!(
            metadata.get("gradientContext"),
            Some(&serde_json::Value::Null)
        );
    }
}

#[tauri::command(async)]
pub fn undo(
    tab_id: u64,
    binary: Option<bool>,
    state: State<AppState>,
) -> Result<tauri::ipc::Response, String> {
    history_response(
        step(tab_id, state, Direction::Undo, binary.unwrap_or(false))?,
        binary,
    )
}

#[tauri::command(async)]
pub fn redo(
    tab_id: u64,
    binary: Option<bool>,
    state: State<AppState>,
) -> Result<tauri::ipc::Response, String> {
    history_response(
        step(tab_id, state, Direction::Redo, binary.unwrap_or(false))?,
        binary,
    )
}

/// Stack state without touching it, for enabling the toolbar buttons on load.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HistoryState {
    pub can_undo: bool,
    pub can_redo: bool,
    pub undo_depth: usize,
    pub redo_depth: usize,
    pub bytes: usize,
}

#[tauri::command]
pub fn history_state(tab_id: u64, state: State<AppState>) -> Result<HistoryState, String> {
    let mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_ref().ok_or("No mesh loaded")?;
    Ok(HistoryState {
        can_undo: mesh.history.can_undo(),
        can_redo: mesh.history.can_redo(),
        undo_depth: mesh.history.undo_depth(),
        redo_depth: mesh.history.redo_depth(),
        bytes: mesh.history.bytes(),
    })
}

// ─── History panel (issue #22) ─────────────────────────────────────────────

/// One row of the history panel: what the operation was and how much it
/// touched. `kind` is the stable wire key from `OpKind::key()`; the frontend
/// maps it to icon + localized label.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HistoryEntryDto {
    pub kind: String,
    pub stroke_id: Option<u64>,
    pub face_count: usize,
    pub bytes: usize,
}

/// Everything the panel renders, in one read-only call. `current` is the
/// jump index of the live state; `max_depth` and `bytes` feed the header so
/// the eviction ceiling (`DEFAULT_MAX_DEPTH` / `DEFAULT_BYTE_BUDGET`) stops
/// being invisible.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HistoryEntriesResult {
    pub current: usize,
    pub max_depth: usize,
    pub bytes: usize,
    /// Applied entries followed by redo steps, in timeline order.
    pub entries: Vec<HistoryEntryDto>,
}

#[tauri::command]
pub fn history_entries(
    tab_id: u64,
    state: State<AppState>,
) -> Result<HistoryEntriesResult, String> {
    let mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_ref().ok_or("No mesh loaded")?;
    Ok(HistoryEntriesResult {
        current: mesh.history.undo_depth(),
        max_depth: mesh.history.max_depth(),
        bytes: mesh.history.bytes(),
        entries: mesh
            .history
            .entries()
            .into_iter()
            .map(|e| HistoryEntryDto {
                kind: e.kind.key().to_string(),
                stroke_id: e.stroke_id,
                face_count: e.face_count,
                bytes: e.bytes,
            })
            .collect(),
    })
}

const PREVIEW_SIDE: u32 = 128;

/// Fixed three-quarter view of the target's face colours. A tiny z-buffer
/// avoids creating a second WebGL scene or sending model geometry over IPC.
fn preview_pixels(mesh: &crate::mesh::model::MeshModel, target: usize) -> Option<Vec<u8>> {
    use nalgebra::Vector3;
    let colors = mesh.history.preview_colors(target, &mesh.face_colors)?;
    let side = PREVIEW_SIDE as usize;
    let mut pixels = vec![0; side * side * 4];
    let mut depth = vec![f32::NEG_INFINITY; side * side];
    let min = Vector3::from(mesh.bbox.min);
    let max = Vector3::from(mesh.bbox.max);
    let center = (max + min) / 2.;
    let scale = (side - 4) as f32 / (max - min).norm().max(1e-6);
    let toward = Vector3::new(0.4f32, -1., 0.4).normalize();
    let right = Vector3::z().cross(&toward).normalize();
    let up = toward.cross(&right);
    let project = |id: u32| {
        let p = (Vector3::from(*mesh.vertices.get(id as usize)?) - center) * scale;
        let mid = side as f32 / 2.;
        Some(Vector3::new(
            mid + p.dot(&right),
            mid - p.dot(&up),
            p.dot(&toward),
        ))
    };
    // Cap overdraw on overlapping geometry while holding the workspace read lock.
    let mut budget = 1_000_000usize;
    for (&[a, b, c], color) in mesh.faces.iter().zip(colors) {
        let (a, b, c) = (project(a)?, project(b)?, project(c)?);
        let u = b - a;
        let v = c - a;
        let normal = u.cross(&v);
        if normal.z.abs() < 1e-6 {
            continue;
        }
        let light = 0.62 + 0.38 * normal.normalize().dot(&Vector3::new(0.36, 0.48, 0.8)).abs();
        let bounds = |a: f32, b: f32, c: f32| {
            (a.min(b).min(c) as usize)..(a.max(b).max(c).ceil() as usize).min(side)
        };
        let xs = bounds(a.x, b.x, c.x);
        let ys = bounds(a.y, b.y, c.y);
        budget = budget.checked_sub(xs.len() * ys.len())?;
        for y in ys {
            for x in xs.clone() {
                let dx = x as f32 + 0.5 - a.x;
                let dy = y as f32 + 0.5 - a.y;
                let s = (dx * v.y - dy * v.x) / normal.z;
                let t = (dy * u.x - dx * u.y) / normal.z;
                if s < 0. || t < 0. || s + t > 1. {
                    continue;
                }
                let z = a.z + s * u.z + t * v.z;
                let i = y * side + x;
                if z <= depth[i] {
                    continue;
                }
                depth[i] = z;
                for channel in 0..3 {
                    pixels[4 * i + channel] = (color[channel] as f32 * light) as u8;
                }
                pixels[4 * i + 3] = 255;
            }
        }
    }
    Some(pixels)
}

#[test]
fn history_preview_renders_the_requested_colour_and_leaves_live_faces_untouched() {
    use crate::mesh::{history::OpKind, model::MeshModel};
    let mut mesh = MeshModel::new();
    mesh.vertices = vec![[0., 0., 0.], [1., 0., 0.], [0., 0., 1.]];
    mesh.faces = vec![[0, 1, 2]];
    mesh.face_colors = vec![[0, 0, 255, 255]];
    mesh.compute_bbox();
    mesh.history
        .record(OpKind::Paint, None, &[(0, [255, 0, 0, 255])], &[]);
    let preview = preview_pixels(&mesh, 0).unwrap();
    assert!(preview.chunks_exact(4).any(|p| p[0] > 100 && p[2] == 0));
    assert_eq!(mesh.face_colors[0], [0, 0, 255, 255]);
    assert_eq!(mesh.history.undo_depth(), 1);
    mesh.face_colors.resize(131_073, [0; 4]);
    assert!(preview_pixels(&mesh, 0).is_none());
}

#[tauri::command]
pub async fn history_preview(
    target: usize,
    current: usize,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<Option<String>, String> {
    use base64::{engine::general_purpose::STANDARD, Engine};
    use image::ImageEncoder;
    let pixels = {
        let guard = state.lock_mesh(tab_id)?;
        let mesh = guard.as_ref().ok_or("No mesh loaded")?;
        if mesh.history.undo_depth() != current {
            return Ok(None);
        }
        preview_pixels(mesh, target)
    };
    let Some(pixels) = pixels else {
        return Ok(None);
    };
    let mut png = Vec::new();
    image::codecs::png::PngEncoder::new(&mut png)
        .write_image(
            &pixels,
            PREVIEW_SIDE,
            PREVIEW_SIDE,
            image::ExtendedColorType::Rgba8,
        )
        .map_err(|e| e.to_string())?;
    Ok(Some(format!(
        "data:image/png;base64,{}",
        STANDARD.encode(png)
    )))
}

/// Jump to state `target` (issue #22): applies every skipped step in ONE
/// call and returns the patch for the final state — the union of all touched
/// faces with their final colours, full-payload whenever labels moved,
/// exactly like a single undo/redo would produce.
#[tauri::command(async)]
pub fn history_jump(
    target: usize,
    tab_id: u64,
    binary: Option<bool>,
    state: State<AppState>,
) -> Result<tauri::ipc::Response, String> {
    let result = jump(target, tab_id, state, binary.unwrap_or(false))?;
    history_response(result, binary)
}

fn jump(
    target: usize,
    tab_id: u64,
    state: State<AppState>,
    binary: bool,
) -> Result<HistoryResult, String> {
    let mut mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_mut().ok_or("No mesh loaded")?;

    let Some(out) = mesh.seek_edit(target) else {
        return Ok(HistoryResult::empty(
            mesh.history.can_undo(),
            mesh.history.can_redo(),
        ));
    };

    let result = history_result(
        mesh,
        "jump",
        out.kind,
        out.faces,
        out.colors,
        out.labels_changed,
        true,
        binary,
    );
    mesh_guard.commit_if(result.applied);
    Ok(result)
}
