use serde::{Deserialize, Serialize};
use tauri::{Emitter, State};

use crate::commands::mesh::AppState;
use crate::mesh::loader::ProgressFn;
use crate::mesh::model::{MeshModel, Segment};
use crate::segment::cross_section::{
    detect_cross_section_features as backend_detect_cross_section_features, CrossSectionRegion,
};
use crate::segment::dihedral::segment_by_dihedral_angle;
use crate::segment::eye::{detect_eye_regions as backend_detect_eye_regions, EyeParams, EyeRegion};
use crate::segment::geometry_fusion::run_geometry_fusion;
use crate::segment::manual::{
    finalize_manual_region_with_progress as backend_finalize_manual_region_with_progress,
    snap_point_to_vertex_on_face, MANUAL_SEGMENT_OFFSET,
};
use crate::segment::multiview::{
    detect_multiview_regions as backend_detect_multiview_regions,
    MultiViewRegion,
};
use crate::segment::planar::{
    detect_planar_regions as backend_detect_planar_regions, PlanarRegion,
};
use crate::segment::recommend::{
    recommend_seeds as backend_recommend_seeds, RecommendWeights, SeedSuggestion,
};
use crate::segment::resegment::resegment_region as resegment_region_impl;
use crate::segment::sdf::segment_by_sdf;
use crate::segment::seeded::{seed_grow as backend_seed_grow, SeedGrowParams, SeedInput};
use crate::segment::split::{split_segment_with_progress as split_segment_impl, SplitMethod, SplitResult};
use crate::segment::template::{detect_eyes_global as backend_detect_eyes_global, TemplateParams};
use crate::segment::{run_segmentation, SegmentationAlgorithm};

/// Flatten per-face `[[r,g,b,a]; N]` into a flat `Vec<u8>` matching `MeshDataDto.faceColors`.
fn flatten_face_colors(colors: &[[u8; 4]]) -> Vec<u8> {
    colors.iter().flat_map(|c| c.iter().copied()).collect()
}

/// Result of auto-segmentation: segment metadata + per-face labels + face colors.
/// `face_colors` is returned so the frontend can repaint newly-touched faces
/// (and preserve existing paint on re-segment) without a full reload.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SegmentResult {
    pub segments: Vec<Segment>,
    pub segment_labels: Vec<u32>,
    pub face_colors: Vec<u8>,
}

/// Manual segment label offset — imported from segment::manual so it stays
/// the single source of truth (auto_segment_* also reuse it).

type PersistedState = (
    Vec<u32>,
    Vec<[u8; 4]>,
    (usize, usize),
    std::collections::HashMap<u32, String>,
    bool,
    u32,
    (usize, usize, usize),
);
fn persisted_state(mesh: &crate::mesh::model::MeshModel) -> PersistedState {
    (
        mesh.segment_labels.clone(),
        mesh.face_colors.clone(),
        (mesh.gradient_faces.len(), mesh.projection_faces.len()),
        mesh.segment_names.clone(),
        mesh.paint_groups.is_some() || mesh.paint_families.is_some(),
        mesh.next_manual_label,
        (
            mesh.history.undo_depth(),
            mesh.history.redo_depth(),
            mesh.history.bytes(),
        ),
    )
}

#[tauri::command]
pub fn auto_segment(
    angle_threshold: f32,
    app: tauri::AppHandle,
    tab_id: u64,
    state: State<AppState>,
) -> Result<SegmentResult, String> {
    log::info!("[cmd:auto_segment] angle_threshold={}", angle_threshold);

    let mut mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_mut().ok_or("No mesh loaded")?;
    let before = persisted_state(mesh);

    // Build progress callback that emits Tauri events
    let app_for_progress = app.clone();
    let progress_cb: Box<ProgressFn> = Box::new(move |fraction: f32, stage: &str| {
        let _ = app_for_progress.emit(
            "segment-progress",
            serde_json::json!({ "progress": fraction, "stage": stage }),
        );
    });

    mesh.paint_groups = None;
    mesh.paint_families = None;
    let segments = segment_by_dihedral_angle(mesh, angle_threshold, &*progress_cb);
    // Auto segmentation rewrites all labels; drop stale history so undo cannot
    // restore pre-auto labels onto the new result — every recorded diff was
    // taken against the labels that were just replaced.
    mesh.history.clear();

    // Emit completion
    let _ = app.emit(
        "segment-progress",
        serde_json::json!({ "progress": 1.0, "stage": "done" }),
    );

    log::info!("[cmd:auto_segment] done: {} segments", segments.len());

    let result = SegmentResult {
        segments,
        segment_labels: mesh.segment_labels.clone(),
        face_colors: flatten_face_colors(&mesh.face_colors),
    };
    let changed = before != persisted_state(mesh);
    mesh_guard.commit_if(changed);
    Ok(result)
}

/// Result of painting a single face into a manual segment (incremental).
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PaintSegmentFaceResult {
    pub face_id: u32,
    pub color: [u8; 4],
    pub segment_label: u32,
}

/// Paint a single face into a manual segment.
///
/// Called during drag: user drags segment brush across faces.
/// - First call: segment_label = None → creates new label
/// - Subsequent calls: segment_label = Some(label) → extends that segment
///
/// Returns the face color for immediate incremental GPU update.
#[tauri::command]
pub fn paint_segment_face(
    tab_id: u64,
    state: State<AppState>,
    face_id: u32,
    segment_label: Option<u32>,
    stroke_id: Option<u64>,
) -> Result<PaintSegmentFaceResult, String> {
    let mut mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_mut().ok_or("No mesh loaded")?;

    let face_count = mesh.faces.len();
    if face_id as usize >= face_count {
        return Err(format!("face_id {} out of range ({})", face_id, face_count));
    }

    let before = (
        mesh.segment_labels[face_id as usize],
        mesh.face_colors[face_id as usize],
        mesh.next_manual_label,
        mesh.gradient_faces.contains_key(&face_id),
    );
    // Continue the stroke's existing segment, or reserve a fresh one on the
    // first face of the drag. Allocation never recycles a retired number —
    // see MeshModel::alloc_manual_label.
    let label = match segment_label {
        Some(l) if l >= MANUAL_SEGMENT_OFFSET => l,
        _ => mesh.alloc_manual_label(),
    };
    let color = crate::mesh::model::MeshModel::manual_label_color(label);

    // Assign label + color to this face, recording both for undo. The drag
    // fires this once per face, so `stroke_id` is what collapses a whole
    // segment-brush gesture into one undo level.
    mesh.apply_segment_paint(stroke_id, face_id, label, color);

    let changed = before
        != (
            mesh.segment_labels[face_id as usize],
            mesh.face_colors[face_id as usize],
            mesh.next_manual_label,
            mesh.gradient_faces.contains_key(&face_id),
        );
    mesh_guard.commit_if(changed);
    Ok(PaintSegmentFaceResult {
        face_id,
        color,
        segment_label: label,
    })
}

/// Result of finalizing a manual segment: updated segment metadata.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FinalizeSegmentResult {
    pub segments: Vec<Segment>,
    pub segment_labels: Vec<u32>,
}

/// Finalize a manual segment after the user finishes painting.
///
/// Rebuilds segment metadata (face counts, names) from current labels.
/// Called once on pointer-up after a segment paint drag.
#[tauri::command]
pub fn finalize_segment(
    tab_id: u64,
    state: State<AppState>,
    segment_label: u32,
) -> Result<FinalizeSegmentResult, String> {
    let mut mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_mut().ok_or("No mesh loaded")?;

    if segment_label < MANUAL_SEGMENT_OFFSET {
        return Err(format!("Invalid manual segment label: {}", segment_label));
    }

    // Rebuild full segment metadata from current labels (single source of truth).
    mesh.rebuild_segments();
    let segments: Vec<Segment> = mesh.sorted_segments();

    log::info!(
        "[cmd:finalize_segment] label={}, total_segments={}",
        segment_label,
        segments.len()
    );

    Ok(FinalizeSegmentResult {
        segments,
        segment_labels: mesh.segment_labels.clone(),
    })
}

/// Result of snapping a clicked 3D point to the nearest mesh vertex.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ManualPointResult {
    pub vertex_index: u32,
    pub face_id: u32,
    pub snapped: [f32; 3],
}

/// Snap a clicked 3D point (model-local coordinates) to the nearest mesh vertex.
/// `face_index` is the triangle hit by the raycaster; it lets the backend snap
/// to the SAME-SIDE vertex (front shell) instead of a global nearest that could
/// land on a back-face vertex through a thin mesh — see
/// `segment::manual::snap_point_to_vertex_on_face`.
#[tauri::command]
pub async fn manual_region_add_point(
    point: [f32; 3],
    face_index: u32,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<ManualPointResult, String> {
    let state = AppState {
        workspace: std::sync::Arc::clone(&state.workspace),
    };
    tauri::async_runtime::spawn_blocking(move || {
        let mesh_guard = state.lock_mesh(tab_id)?;
        let mesh = mesh_guard.as_ref().ok_or("No mesh loaded")?;
        let (vertex_index, snapped) = snap_point_to_vertex_on_face(mesh, &point, face_index)
            .ok_or("No vertex found near point")?;
        let face_id = mesh.face_of_vertex(vertex_index).ok_or("Vertex has no incident face")?;
        Ok(ManualPointResult { vertex_index, face_id, snapped })
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Finalize a manual region from an ordered list of clicked 3D points.
/// Closes the loop (last point connects back to first), builds the enclosed
/// region via geodesic surface paths + bounded flood fill, and assigns a fresh
/// manual segment label. See segment::manual::finalize_manual_region.
#[derive(Serialize)]
pub struct ManualRegionResult {
    label: u32,
    #[serde(flatten)]
    region: SegmentResult,
}

#[tauri::command]
pub async fn finalize_manual_region(
    points: Vec<[f32; 3]>,
    face_indices: Vec<u32>,
    app: tauri::AppHandle,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<ManualRegionResult, String> {
    let state = AppState {
        workspace: std::sync::Arc::clone(&state.workspace),
    };
    tauri::async_runtime::spawn_blocking(move || {
        let mut mesh = state.take_mesh(tab_id)?;

        // The frontend's ProgressBar overlay is driven by these events (the
        // finalize hook flips isLoading around the invoke). The dominant stage is
        // `manual:loop` — one A* per gap between clicked points.
        let app_for_progress = app.clone();
        let progress: Box<ProgressFn> = Box::new(move |fraction: f32, stage: &str| {
            emit_fuse_progress(&app_for_progress, fraction, stage);
        });
        let (label, _) = backend_finalize_manual_region_with_progress(
            &mut mesh,
            &points,
            &face_indices,
            &*progress,
        )?;
        mesh.commit();

        emit_fuse_progress(&app, 1.0, "done");

        let result = SegmentResult {
            segments: mesh.sorted_segments(),
            segment_labels: mesh.segment_labels.clone(),
            face_colors: flatten_face_colors(&mesh.face_colors),
        };
        Ok(ManualRegionResult {
            label,
            region: result,
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Smart auto-segmentation via Shape Diameter Function (Tier 0).
/// Produces semantic "parts" (thin vs thick) instead of the dihedral
/// normal-only clusters. `k = 0` auto-estimates cluster count from SDF peaks.
#[tauri::command]
pub fn auto_segment_smart(
    k: u32,
    app: tauri::AppHandle,
    tab_id: u64,
    state: State<AppState>,
) -> Result<SegmentResult, String> {
    log::info!("[cmd:auto_segment_smart] k={}", k);
    let mut mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_mut().ok_or("No mesh loaded")?;
    let before = persisted_state(mesh);

    let app_for_progress = app.clone();
    let progress_cb: Box<ProgressFn> = Box::new(move |fraction: f32, stage: &str| {
        let _ = app_for_progress.emit(
            "segment-progress",
            serde_json::json!({ "progress": fraction, "stage": stage }),
        );
    });
    let segments = segment_by_sdf(mesh, k, &*progress_cb);
    // Auto segmentation rewrites all labels; drop stale history (see auto_segment).
    mesh.history.clear();

    let _ = app.emit(
        "segment-progress",
        serde_json::json!({ "progress": 1.0, "stage": "done" }),
    );
    log::info!("[cmd:auto_segment_smart] done: {} parts", segments.len());

    let result = SegmentResult {
        segments,
        segment_labels: mesh.segment_labels.clone(),
        face_colors: flatten_face_colors(&mesh.face_colors),
    };
    let changed = before != persisted_state(mesh);
    mesh_guard.commit_if(changed);
    Ok(result)
}

/// What the frontend has to replace after a merge.
///
/// No `face_colors`: a merge moves labels and leaves the paint alone, so
/// shipping the whole colour buffer back would be several megabytes of JSON
/// describing a buffer that did not change.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct MergeResult {
    pub segments: Vec<Segment>,
    pub segment_labels: Vec<u32>,
    pub moved_faces: usize,
}

/// Absorb `source_ids` into `target_id`, so they become one region.
///
/// The target is chosen by the caller rather than inferred (largest region,
/// lowest label, …): every inference rule is wrong for some selection, and the
/// panel already knows which row the user anchored the selection on.
#[tauri::command]
pub fn merge_segments(
    target_id: u32,
    source_ids: Vec<u32>,
    tab_id: u64,
    state: State<AppState>,
) -> Result<MergeResult, String> {
    log::info!(
        "[cmd:merge_segments] target={} sources={:?}",
        target_id,
        source_ids
    );
    let mut mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_mut().ok_or("No mesh loaded")?;
    let moved_faces = mesh.merge_segments(target_id, &source_ids)?;
    let result = MergeResult {
        segments: mesh.sorted_segments(),
        segment_labels: mesh.segment_labels.clone(),
        moved_faces,
    };
    mesh_guard.commit_if(moved_faces > 0);
    Ok(result)
}

/// Split a selected region at creases or at whole-plate geometry fusion boundaries.
/// Returns label changes only. Both methods are undoable and preserve paint.
#[tauri::command]
pub async fn split_segment(
    label: u32,
    method: SplitMethod,
    tab_id: u64,
    app: tauri::AppHandle,
    state: State<'_, AppState>,
) -> Result<SplitResult, String> {
    log::info!("[cmd:split_segment] label={} method={:?}", label, method);
    let mut mesh = state.take_mesh(tab_id)?;
    let result = split_segment_impl(&mut mesh, label, &method, move |frac, stage| {
        emit_fuse_progress(&app, frac, stage);
    })?;
    log::info!(
        "[cmd:split_segment] moved {} faces; kept_label={} new_label={}",
        result.moved_faces,
        result.kept_label,
        result.new_label
    );
    if result.moved_faces > 0 {
        mesh.commit();
    }
    Ok(result)
}

/// Give a region a user-facing name, or clear it back to "Region N".
///
/// Returns the whole segment list rather than an acknowledgement: the panel
/// renders straight off that vector, and handing back one patched row would
/// mean the frontend has to splice it into two separate store slices
/// (`meshData.segments` and the top-level `segments`) and keep them in sync.
///
/// Deliberately **not** recorded in the undo history. The history is a face
/// diff — it stores `(face, colour)` and `(face, label)` pairs and replays them
/// by swapping buffer entries — and a rename touches zero faces. Threading it
/// through would mean a third payload shape on every entry plus a name-aware
/// `HistoryOutcome`, all to undo an edit the user can reverse by typing. The
/// separation is also what keeps an unrelated Ctrl+Z from silently reverting a
/// name the user set five strokes ago.
#[tauri::command]
pub fn rename_segment(
    segment_id: u32,
    name: String,
    tab_id: u64,
    state: State<AppState>,
) -> Result<Vec<Segment>, String> {
    log::info!("[cmd:rename_segment] id={} name={:?}", segment_id, name);
    let mut mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_mut().ok_or("No mesh loaded")?;
    let before = mesh.segment_names.get(&segment_id).cloned();
    mesh.rename_segment(segment_id, &name)?;
    let changed = before != mesh.segment_names.get(&segment_id).cloned();
    let result = mesh.sorted_segments();
    mesh_guard.commit_if(changed);
    Ok(result)
}

/// Unified multi-algorithm auto-segmentation entry point. The UI sends a single
/// `algorithm` enum (dihedral | shapeDiameter | curvatureKMeans) with its
/// parameters; the backend dispatches via `run_segmentation`. One interface
/// replaces the previous per-algorithm commands (REFUTE: avoid N near-identical
/// commands and the configuration drift that caused).
/// `preserve_manual` is optional and defaults to **true**: omitting it must not
/// silently pick the destructive branch. A caller that forgets the argument
/// (or an older frontend bundle) keeps the user's hand-drawn regions; wiping
/// them stays something you have to ask for explicitly.
#[tauri::command]
pub async fn auto_segment_v2(
    algorithm: SegmentationAlgorithm,
    preserve_manual: Option<bool>,
    app: tauri::AppHandle,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<SegmentResult, String> {
    let preserve_manual = preserve_manual.unwrap_or(true);
    log::info!(
        "[cmd:auto_segment_v2] algorithm={:?} preserve_manual={}",
        algorithm,
        preserve_manual
    );

    let app_for_progress = app.clone();
    let progress_cb: Box<ProgressFn> = Box::new(move |fraction: f32, stage: &str| {
        let _ = app_for_progress.emit(
            "segment-progress",
            serde_json::json!({ "progress": fraction, "stage": stage }),
        );
    });

    // Take the mesh OUT of the shared Mutex for the whole (potentially very long)
    // segmentation so a concurrent *synchronous* command on the main thread
    // cannot freeze waiting on this lock (REFUTE major-1: a held MutexGuard on a
    // worker thread makes every main-thread sync command block on `lock()`).
    // Tauri v2 runs this async command on its multi-threaded tokio runtime, so
    // the heavy work no longer blocks the webview thread (the "(未响应)" freeze).
    // The mesh is restored afterwards; any command that races in during compute
    // sees "No mesh loaded" instead of stalling the UI.
    let mut mesh = state.take_mesh(tab_id)?;

    let segments = run_segmentation(&mut mesh, &algorithm, preserve_manual, &*progress_cb);
    // Auto segmentation rewrites all labels; drop stale history (see auto_segment).
    mesh.history.clear();

    let _ = app.emit(
        "segment-progress",
        serde_json::json!({ "progress": 1.0, "stage": "done" }),
    );
    log::info!("[cmd:auto_segment_v2] done: {} segments", segments.len());

    // Auto segmentation never mutates face colours (only labels), so shipping the
    // full colour buffer back would be several megabytes of identical JSON that
    // also forces a full front-end repaint (REFUTE major-5). Mirror
    // MergeResult/SplitResult: return labels + metadata only.
    let labels = mesh.segment_labels.clone();

    mesh.commit();
    Ok(SegmentResult {
        segments,
        segment_labels: labels,
        face_colors: Vec::new(),
    })
}

/// Wipe the current segmentation AND all face paint, returning the mesh to its
/// freshly-loaded "uncoloured" state. This is the missing "I don't like the
/// auto-segment, let me start over" affordance (REFUTE iteration 57): previously
/// the only escape was re-loading the model, because `auto_segment_v2` clears the
/// undo stack and there was no dedicated reset command.
///
/// Kept as a free function so it is unit-testable without standing up an
/// `AppState`/`Mutex`. The command below is a thin wrapper around it.
pub(crate) fn reset_mesh_state(mesh: &mut MeshModel) {
    let n = mesh.faces.len();
    mesh.segment_labels = vec![0u32; n];
    mesh.segments.clear();
    mesh.segment_names.clear();
    mesh.paint_groups = None;
    mesh.paint_families = None;
    mesh.next_manual_label = MANUAL_SEGMENT_OFFSET;
    mesh.init_default_colors();
    mesh.history.clear();
}

#[tauri::command]
pub fn reset_segmentation(tab_id: u64, state: State<AppState>) -> Result<SegmentResult, String> {
    let mut mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_mut().ok_or("No mesh loaded")?;
    let before = persisted_state(mesh);
    reset_mesh_state(mesh);
    let labels = mesh.segment_labels.clone();
    let face_colors = flatten_face_colors(&mesh.face_colors);
    let result = SegmentResult {
        segments: Vec::new(),
        segment_labels: labels,
        face_colors,
    };
    let changed = before != persisted_state(mesh);
    mesh_guard.commit_if(changed);
    Ok(result)
}

/// Re-run any segmentation algorithm on a single existing region, replacing it
/// with the sub-regions the algorithm finds inside it. See
/// `segment::resegment::resegment_region` — this command only wraps it with the
/// same take/restore-mesh + progress-emit pattern as `auto_segment_v2` so the
/// heavy work runs off the main thread and does not freeze the webview.
#[tauri::command]
pub async fn resegment_region(
    label: u32,
    algorithm: SegmentationAlgorithm,
    app: tauri::AppHandle,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<SegmentResult, String> {
    log::info!(
        "[cmd:resegment_region] label={} algorithm={:?}",
        label,
        algorithm
    );

    let app_for_progress = app.clone();
    let progress_cb: Box<ProgressFn> = Box::new(move |fraction: f32, stage: &str| {
        let _ = app_for_progress.emit(
            "segment-progress",
            serde_json::json!({ "progress": fraction, "stage": stage }),
        );
    });

    // Take the mesh out of the shared Mutex for the (potentially long) sub-mesh
    // segmentation — mirror auto_segment_v2's rationale.
    let mut mesh = state.take_mesh(tab_id)?;

    let inner = resegment_region_impl(&mut mesh, label, &algorithm, &*progress_cb)
        .map_err(|e| e.to_string())?;

    let _ = app.emit(
        "segment-progress",
        serde_json::json!({ "progress": 1.0, "stage": "done" }),
    );
    log::info!(
        "[cmd:resegment_region] done: {} sub-regions ({} faces moved)",
        inner.region_count,
        inner.moved_faces
    );

    // Re-segmentation is a local edit, so unlike auto_segment_v2 it must NOT
    // clear history — `resegment_region_impl` already recorded an `OpKind::Split`
    // undo op, letting the user undo the refine just like a split.
    let labels = mesh.segment_labels.clone();

    mesh.commit();
    Ok(SegmentResult {
        segments: inner.segments,
        segment_labels: labels,
        face_colors: Vec::new(),
    })
}

/// Seeded watershed segmentation (iteration 50): the user drops a few seed points
/// (one per region) and the algorithm grows each into a region using feature-edge
/// barriers + geodesic nearest-seed Voronoi, with a fallback that fills any
/// unseeded patch from the geodesic-nearest seed across barriers.
#[tauri::command]
pub fn seed_grow(
    seeds: Vec<SeedInput>,
    barrier_deg: f32,
    optimizer: bool,
    app: tauri::AppHandle,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<SegmentResult, String> {
    log::info!(
        "[cmd:seed_grow] seeds={} barrier_deg={:.1} optimizer={}",
        seeds.len(),
        barrier_deg,
        optimizer
    );

    let params = SeedGrowParams {
        barrier_deg,
        optimizer,
    };

    let mut mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_mut().ok_or("No mesh loaded")?;
    let before = persisted_state(mesh);

    let inner = backend_seed_grow(mesh, &seeds, &params).map_err(|e| e.to_string())?;

    let _ = app.emit(
        "segment-progress",
        serde_json::json!({ "progress": 1.0, "stage": "done" }),
    );
    log::info!(
        "[cmd:seed_grow] done: {} regions ({} faces moved)",
        inner.region_count,
        inner.moved_faces
    );

    let result = SegmentResult {
        segments: inner.segments,
        segment_labels: inner.segment_labels,
        face_colors: flatten_face_colors(&mesh.face_colors),
    };
    let changed = before != persisted_state(mesh);
    mesh_guard.commit_if(changed);
    Ok(result)
}

/// Suggest seed locations for the seeded-watershed tool (iteration 52). Returns
/// up to `count` candidate points spread across the mesh and biased toward
/// region interiors (weighted farthest-point sampling over face centroids — see
/// `segment::recommend`). These are ADVISORY: the frontend shows them as ghost
/// markers the user accepts (click → becomes a real seed) or ignores. They do
/// not participate in `seed_grow` until accepted. Read-only: the mesh is never
/// mutated, so no history interaction is needed.
#[tauri::command]
pub fn recommend_seeds(
    count: usize,
    curvature: f32,
    concavity: f32,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<Vec<SeedSuggestion>, String> {
    log::info!(
        "[cmd:recommend_seeds] count={} curvature={} concavity={}",
        count,
        curvature,
        concavity
    );
    let mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_ref().ok_or("No mesh loaded")?;
    let weights = RecommendWeights {
        curvature,
        concavity,
    };
    let suggestions = backend_recommend_seeds(mesh, count, weights);
    log::info!(
        "[cmd:recommend_seeds] done: {} suggestions",
        suggestions.len()
    );
    Ok(suggestions)
}

/// Layer 1 of the planar-region fusion study (`docs/09`): detect the mesh's
/// continuous planar regions and return them as ADVISORY seed suggestions.
///
/// Each returned [`PlanarRegion`] carries a representative interior `seed`
/// (a `SeedSuggestion` the frontend can drop straight into the existing
/// ghost-suggestion → `seed_grow` union path, iter58-64) plus `boundary_edges`
/// so the flat patch can be outlined on the model. Read-only: the mesh is never
/// mutated. Like `recommend_seeds`, a region is purely advisory — the user
/// accepts it (click → becomes a real seed) or ignores it, and nothing reaches
/// `seed_grow` until accepted.
#[tauri::command]
pub fn detect_planar_regions(
    angle_threshold_deg: f32,
    dist_thr_factor: f32,
    min_region_faces: u32,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<Vec<PlanarRegion>, String> {
    log::info!(
        "[cmd:detect_planar_regions] angle={:.1}° dist_factor={:.4} min_faces={}",
        angle_threshold_deg,
        dist_thr_factor,
        min_region_faces
    );
    let mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_ref().ok_or("No mesh loaded")?;
    let params = crate::segment::planar::PlanarParams {
        angle_thr_deg: angle_threshold_deg,
        dist_thr_factor,
        min_region_faces: min_region_faces as usize,
    };
    let regions = backend_detect_planar_regions(mesh, &params);
    log::info!(
        "[cmd:detect_planar_regions] done: {} planar regions",
        regions.len()
    );
    Ok(regions)
}

/// Eye-region semantic detection (docs/10 REVISE): given a user ROI that bounds
/// an eye, classify its faces into socket / eyelid / globe / sclera and return
/// them as advisory regions with boundary edges. Read-only — the mesh is never
/// mutated, mirroring `detect_planar_regions`.
#[tauri::command]
pub fn detect_eye_regions(
    roi_faces: Vec<u32>,
    tab_id: u64,
    state: State<AppState>,
) -> Result<Vec<EyeRegion>, String> {
    log::info!("[cmd:detect_eye_regions] roi_faces={}", roi_faces.len());
    let mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_ref().ok_or("No mesh loaded")?;
    let regions = backend_detect_eye_regions(mesh, &roi_faces, &EyeParams::default());
    log::info!(
        "[cmd:detect_eye_regions] done: {} eye regions",
        regions.len()
    );
    Ok(regions)
}

/// Global eye-region detection (Stage 1): scan the whole mesh for symmetric
/// eye-like bumps without requiring a user-supplied ROI. Returns the same
/// `EyeRegion` structure as the ROI-based path so the frontend can render and
/// fuse them uniformly.
#[tauri::command]
pub async fn detect_eye_regions_auto(
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<Vec<EyeRegion>, String> {
    let state = AppState {
        workspace: std::sync::Arc::clone(&state.workspace),
    };
    tauri::async_runtime::spawn_blocking(move || {
        let mesh_guard = state.lock_mesh(tab_id)?;
        let mesh = mesh_guard.as_ref().ok_or("No mesh loaded")?;
        Ok(backend_detect_eyes_global(mesh, &TemplateParams::default()))
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Layer 3 of the planar-region fusion study (`docs/09`): the **machine-vision
/// (MultiView 3→2→3) evidence channel**. Detects coherent regions by projecting
/// the mesh from multiple views, growing 2D-connected regions per view, then
/// back-projecting and cutting a weighted face–face match graph.
///
/// Each returned [`MultiViewRegion`] carries a representative interior `seed`
/// (a `SeedSuggestion` the frontend can drop straight into the existing
/// ghost-suggestion → `seed_grow` union path, iter58-64) plus `boundary_edges`
/// so the cluster can be outlined on the model. Read-only: the mesh is never
/// mutated. Like `recommend_seeds` / `detect_planar_regions`, a region is purely
/// advisory — the user accepts it (click → becomes a real seed) or ignores it.
#[tauri::command]
pub fn detect_multiview_regions(
    view_count: u32,
    angle_threshold_deg: f32,
    min_region_faces: u32,
    match_threshold: u32,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<Vec<MultiViewRegion>, String> {
    log::info!(
        "[cmd:detect_multiview_regions] views={} angle={:.1}° min_faces={} match={}",
        view_count,
        angle_threshold_deg,
        min_region_faces,
        match_threshold
    );
    let mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_ref().ok_or("No mesh loaded")?;
    let params = crate::segment::multiview::MultiViewParams {
        view_count: view_count as usize,
        angle_thr_deg: angle_threshold_deg,
        min_region_faces: min_region_faces as usize,
        match_threshold: match_threshold as usize,
    };
    let regions = backend_detect_multiview_regions(mesh, &params);
    log::info!(
        "[cmd:detect_multiview_regions] done: {} multiview regions",
        regions.len()
    );
    Ok(regions)
}

/// Layer 2 of the planar-region fusion study (`docs/09`): the **ray / plane
/// enhancement evidence channel**. Marches a slice plane along each principal
/// axis and reports the *feature cross-sections* — positions where the
/// cross-sectional profile changes sharply (the "面积/轮廓对路径的导数超过阈值
/// 处即特征边界" criterion from docs/09 §1.2).
///
/// Each returned [`CrossSectionRegion`] carries the slice plane, its position,
/// the profile metric, a generalized-winding-number inside/outside confidence
/// (Jacobson 2013, stays well-defined on open meshes), and `boundary_edges` —
/// the actual 3D contour of the cross-section, drawn as `lineSegments`. This is
/// **visual-only evidence**: it never mutates the mesh and is NOT folded into
/// `seed_grow` (a slice is a plane, not a face — docs/09 Layer 2 = "不裁决").
#[tauri::command]
pub fn detect_cross_section_features(
    planes_per_axis: u32,
    feature_threshold: f32,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<Vec<CrossSectionRegion>, String> {
    log::info!(
        "[cmd:detect_cross_section_features] planes/axis={} feature_threshold={:.2}",
        planes_per_axis,
        feature_threshold
    );
    let mesh_guard = state.lock_mesh(tab_id)?;
    let mesh = mesh_guard.as_ref().ok_or("No mesh loaded")?;
    let params = crate::segment::cross_section::CrossSectionParams {
        planes_per_axis: planes_per_axis as usize,
        feature_threshold,
    };
    let regions = backend_detect_cross_section_features(mesh, &params);
    log::info!(
        "[cmd:detect_cross_section_features] done: {} feature cross-sections",
        regions.len()
    );
    Ok(regions)
}

/// Layer 4 (docs/09): fuse the planar (Layer 1) and multiview (Layer 3) region
/// *memberships* into one partition via edge-level majority vote, then commit it
/// to the mesh (manual labels + colour + one undo entry) — the same落盘 path as
/// `seed_grow`, but the region boundaries now come from the algorithms' actual
/// face membership instead of a re-grown Voronoi over seed points.
///
/// This is the fix for the user's "the algorithms sketch useful regions but the
/// real partition is still just seeds" complaint. Detection parameters are the
/// same defaults the SeedPanel already uses (planar 15° / M·1/30, multiview 12
/// views / 20° / match 1); only the fusion knobs are exposed:
/// `cut_threshold` (edge cut vote margin, 1 = cut must outvote keep) and
/// `min_region_faces` (post-fusion tiny-region filter, 0 = auto).
/// Emit a `segment-progress` event for the fuse pipeline. A module-level fn
/// (not a closure) so the per-view / per-stage callbacks below can borrow
/// `app` without lifetime fights.
fn emit_fuse_progress(app: &tauri::AppHandle, frac: f32, stage: &str) {
    let _ = app.emit(
        "segment-progress",
        serde_json::json!({ "progress": frac.clamp(0.0, 1.0), "stage": stage }),
    );
}

#[tauri::command]
pub async fn fuse_segmentation(
    cut_threshold: i32,
    min_region_faces: u32,
    dihedral_deg: f32,
    eye_face_indices: Option<Vec<Vec<u32>>>,
    app: tauri::AppHandle,
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<SegmentResult, String> {
    log::info!(
        "[cmd:fuse_segmentation] cut_threshold={} min_region_faces={} dihedral_deg={:.1} eye_sets={}",
        cut_threshold,
        min_region_faces,
        dihedral_deg,
        eye_face_indices.as_ref().map(|v| v.len()).unwrap_or(0)
    );

    // Take the mesh out for the whole compute (mirror auto_segment_v2) so a
    // concurrent sync command cannot stall on the lock.
    let mut mesh = state.take_mesh(tab_id)?;

    let progress_app = app.clone();
    let eye_sets = eye_face_indices.unwrap_or_default();
    let (result, channels, durations) = run_geometry_fusion(
        &mut mesh,
        cut_threshold,
        min_region_faces,
        dihedral_deg,
        &eye_sets,
        move |fraction, stage| emit_fuse_progress(&progress_app, fraction, stage),
    )?;
    let [planar_ms, multiview_ms, dihedral_ms, vote_ms, total_ms] = durations;
    let [planar_count, multiview_count, dihedral_count] = channels;

    let _ = app.emit(
        "segment-progress",
        serde_json::json!({ "progress": 1.0, "stage": "done" }),
    );
    log::info!(
        "[cmd:fuse_segmentation] done: {} regions ({} faces moved); timings ms planar={} multiview={} dihedral={} vote={} total={}",
        result.region_count,
        result.moved_faces,
        planar_ms,
        multiview_ms,
        dihedral_ms,
        vote_ms,
        total_ms
    );
    // Surface a structured breakdown to the UI so the user can read *why* the
    // button produced e.g. 535 regions on a smooth model and tweak the knobs.
    // Also written to the log; emitted on `fused-debug` (camelCase) for the
    // frontend to pick up.
    let _ = app.emit(
        "fuse-debug",
        serde_json::json!({
            "stage": "fuse-done",
            "channels": {
                "planar": planar_count,
                "multiview": multiview_count,
                "dihedral": dihedral_count,
                "eye": eye_sets.len(),
            },
            "cutThreshold": cut_threshold,
            "minRegionFaces": min_region_faces,
            "rawComponents": result.region_count,
            "edgeTotal": result.edge_total.unwrap_or(0),
            "edgeCut": result.edge_cut.unwrap_or(0),
            "planarVoteEdges": result.planar_vote_edges,
            "planarCutVotes": result.planar_cut_votes,
            "multiviewVoteEdges": result.multiview_vote_edges,
            "multiviewCutVotes": result.multiview_cut_votes,
            "dihedralCutVotes": result.dihedral_cut_votes,
            "eyeCutVotes": result.eye_cut_votes,
            "regionSizeMin": result.region_size_min,
            "regionSizeMax": result.region_size_max,
            "regionSizeMedian": result.region_size_median,
            "regionsBeforeMerge": result.regions_before_merge,
            "regionsAfterMerge": result.regions_after_merge,
            "mergePasses": result.merge_passes,
            "durationsMs": {
                "planar": planar_ms,
                "multiview": multiview_ms,
                "dihedral": dihedral_ms,
                "vote": vote_ms,
                "total": total_ms,
            },
            "minFaces": result.min_faces,
            "tinyRegionsBeforeMerge": result.tiny_regions_before_merge,
        }),
    );

    let labels = result.segment_labels.clone();
    let face_colors = flatten_face_colors(&mesh.face_colors);

    mesh.commit();
    Ok(SegmentResult {
        segments: result.segments,
        segment_labels: labels,
        face_colors,
    })
}


#[cfg(test)]
mod reset_tests {
    use super::*;
    use crate::mesh::model::{MeshModel, DEFAULT_FACE_COLOR};
    use std::{
        fs,
        io::{BufWriter, Write},
        path::{Path, PathBuf},
    };

    #[derive(Deserialize)]
    struct BaselineCase {
        input: PathBuf,
        plate: Option<usize>,
        #[serde(default)]
        reference_patches: bool,
        #[serde(default)]
        white_only: bool,
        #[serde(default)]
        white_topology: bool,
        #[serde(default)]
        binary_white: bool,
    }

    #[derive(Serialize)]
    #[serde(rename_all = "camelCase")]
    struct WhiteBaseline<'a> {
        partition_mode: &'static str,
        vertices: &'a [[f32; 3]],
        faces: &'a [[u32; 3]],
        labels: &'a [u32],
    }

    fn write_baseline_case(results: &Path, index: usize, payload: &impl Serialize) {
        let dest = results.join(format!("{index}.json"));
        let tmp = dest.with_extension("tmp");
        let mut writer = BufWriter::new(fs::File::create(&tmp).unwrap());
        serde_json::to_writer(&mut writer, payload).unwrap();
        writer.flush().unwrap();
        fs::rename(tmp, dest).unwrap();
    }

    fn write_native_words(path: &Path, words: impl Iterator<Item = [u8; 4]>) {
        let mut writer = BufWriter::new(fs::File::create(path).unwrap());
        for word in words {
            writer.write_all(&word).unwrap();
        }
        writer.flush().unwrap();
    }

    fn write_white_baseline(results: &Path, index: usize, data: WhiteBaseline<'_>, binary: bool) {
        if !binary {
            write_baseline_case(results, index, &data);
            return;
        }
        let folder = tempfile::tempdir_in(results).unwrap();
        let dir = folder.path();
        write_native_words(&dir.join("v"), data.vertices.iter().flatten().map(|v| v.to_le_bytes()));
        write_native_words(&dir.join("f"), data.faces.iter().flatten().map(|v| v.to_le_bytes()));
        write_native_words(&dir.join("labels"), data.labels.iter().map(|v| v.to_le_bytes()));
        fs::rename(dir, results.join(format!("{index}.white"))).unwrap();
        write_baseline_case(results, index, &serde_json::json!({
            "partitionMode": data.partition_mode, "formatVersion": 1,
            "vertexCount": data.vertices.len(), "faceCount": data.faces.len(),
        }));
    }

    fn write_traced_white_baseline(
        results: &Path,
        index: usize,
        mesh: MeshModel,
        trace: crate::threemf::WhiteTopologyTrace,
        binary: bool,
    ) {
        let folder = tempfile::tempdir_in(results).unwrap();
        let dir = folder.path();
        assert_eq!(mesh.vertices.len(), trace.world_vertices.len());
        assert_eq!(mesh.faces.len(), trace.parents.len());
        write_native_words(&dir.join("v"), mesh.vertices.iter().flatten().map(|v| v.to_le_bytes()));
        write_native_words(&dir.join("f"), mesh.faces.iter().flatten().map(|v| v.to_le_bytes()));
        write_native_words(&dir.join("parents"), trace.parents.iter().map(|v| v.to_le_bytes()));
        let exact_translation = mesh.vertices.iter().zip(&trace.world_vertices).all(|(local, world)| {
            (0..3).all(|axis| {
                ((f64::from(local[axis]) + trace.world_offset[axis]) as f32).to_bits() == world[axis].to_bits()
            })
        });
        let mut info = serde_json::json!({ "formatVersion": 1, "worldOffset": trace.world_offset });
        if !exact_translation {
            write_native_words(&dir.join("worldVertices"), trace.world_vertices.iter().flatten().map(|v| v.to_le_bytes()));
            info["worldVertices"] = "worldVertices".into();
        }
        fs::write(dir.join("info.json"), serde_json::to_vec(&info).unwrap()).unwrap();
        fs::rename(dir, results.join(format!("{index}.native"))).unwrap();
        let labels = vec![1; trace.faces.len()];
        write_white_baseline(results, index, WhiteBaseline {
            partition_mode: "white_topology",
            vertices: &trace.vertices,
            faces: &trace.faces,
            labels: &labels,
        }, binary);
        println!("case {index}: {} source faces, {} native faces [white_topology]", trace.faces.len(), mesh.faces.len());
    }

    #[test]
    #[ignore = "set CYM_FUSION_CASES and CYM_FUSION_RESULTS to run on real input files"]
    fn record_geometry_fusion_baseline() {
        let manifest = std::env::var_os("CYM_FUSION_CASES").expect("set CYM_FUSION_CASES");
        let results =
            PathBuf::from(std::env::var_os("CYM_FUSION_RESULTS").expect("set CYM_FUSION_RESULTS"));
        let cases: Vec<BaselineCase> = serde_json::from_slice(&fs::read(manifest).unwrap()).unwrap();
        assert!(!cases.is_empty());
        assert!(
            cases.iter().all(|case| !(case.reference_patches && case.white_only)),
            "white_only and reference_patches are mutually exclusive"
        );
        assert!(cases.iter().all(|case| !(case.white_topology || case.binary_white) || case.white_only),
            "white_topology and binary_white require white_only");
        fs::create_dir_all(&results).unwrap();
        let progress = |_, _: &str| {};

        let mut layout: Option<crate::threemf::ProjectLayout> = None;
        let truth_dir = if cases.iter().any(|case| !case.white_only) {
            std::env::var_os("CYM_FUSION_TRUTH").map(PathBuf::from)
        } else {
            None
        };
        if let Some(dir) = &truth_dir {
            fs::create_dir_all(dir).unwrap();
        }
        for (index, case) in cases.into_iter().enumerate() {
            if case.white_topology {
                let (mesh, trace) = if let Some(plate) = case.plate {
                    crate::threemf::load_plate_with_white_topology(&case.input, plate, &progress).unwrap()
                } else {
                    let mesh = crate::mesh::loader::load_stl(&case.input, &progress).unwrap();
                    let trace = crate::threemf::WhiteTopologyTrace {
                        vertices: mesh.vertices.clone(),
                        faces: mesh.faces.clone(),
                        world_vertices: mesh.vertices.clone(),
                        parents: (0..mesh.faces.len() as u32).collect(),
                        world_offset: [0.; 3],
                    };
                    (mesh, trace)
                };
                write_traced_white_baseline(&results, index, mesh, trace, case.binary_white);
                continue;
            }
            let mut mesh = match case.plate {
                Some(plate) => {
                    if let Some(project) = layout.as_ref().filter(|p| p.applies_to(&case.input)) {
                        project.load(&case.input, plate, &progress).unwrap().mesh
                    } else {
                        let (info, first, cache) =
                            crate::threemf::open_active_plate(&case.input, &progress).unwrap();
                        layout = cache;
                        if info.active_index == plate {
                            first.mesh
                        } else {
                            layout
                                .as_ref()
                                .unwrap()
                                .load(&case.input, plate, &progress)
                                .unwrap()
                                .mesh
                        }
                    }
                }
                None => crate::mesh::loader::load_stl(&case.input, &progress).unwrap(),
            };
            if case.white_only {
                mesh.segment_labels.resize(mesh.faces.len(), 1);
                mesh.segment_labels.fill(1);
                write_white_baseline(
                    &results,
                    index,
                    WhiteBaseline {
                        partition_mode: "white_only",
                        vertices: &mesh.vertices,
                        faces: &mesh.faces,
                        labels: &mesh.segment_labels,
                    },
                    case.binary_white,
                );
                println!("case {index}: {} faces [white_only]", mesh.faces.len());
                continue;
            }
            // Keep evaluation-only data out of the geometry passed to the predictor.
            if let Some(dir) = &truth_dir {
                let mut file =
                    BufWriter::new(fs::File::create(dir.join(format!("{index}.json"))).unwrap());
                serde_json::to_writer(&mut file, &serde_json::json!({
                    "slots": mesh.source_material_slots,
                    "parts": mesh.authored_assembly.as_ref().and_then(|hints| hints.for_mesh(&mesh)),
                })).unwrap();
                file.flush().unwrap();
            }
            mesh.source_material_slots.clear();
            mesh.source_material_colors.clear();
            // Keep the source face IDs and strip appearance and previous segmentation.
            mesh.init_default_colors();
            mesh.segment_labels.fill(0);
            mesh.segments.clear();
            mesh.segment_names.clear();
            mesh.hidden_labels.clear();
            mesh.history = Default::default();

            let (labels, region_count, channels, compute_ms, partition_mode, parameters) =
                if case.reference_patches {
                    mesh.authored_assembly = None;
                    mesh.next_manual_label = MANUAL_SEGMENT_OFFSET;
                    let started = std::time::Instant::now();
                    let labels = crate::segment::geometry_fusion::reference_partition(&mut mesh)
                        .unwrap();
                    (
                        labels,
                        mesh.segments.len(),
                        None,
                        started.elapsed().as_millis() as u64,
                        "reference_partition",
                        serde_json::json!({
                            "cutThreshold": 2, "dihedralDeg": 5, "eyeSets": 0,
                            "mergePolicy": "reference",
                        }),
                    )
                } else {
                    let (result, channels, durations) =
                        run_geometry_fusion(&mut mesh, 2, 0, 5.0, &[], progress).unwrap();
                    (
                        result.segment_labels,
                        result.region_count,
                        Some(channels),
                        durations[4],
                        "q0",
                        serde_json::json!({
                            "cutThreshold": 2, "minRegionFaces": 0, "dihedralDeg": 5, "eyeSets": 0,
                        }),
                    )
                };
            assert_eq!(labels.len(), mesh.faces.len());
            write_baseline_case(
                &results,
                index,
                &serde_json::json!({
                    "source": case.input,
                    "plateIndex": case.plate,
                    "partitionMode": partition_mode,
                    "parameters": parameters,
                    "vertices": mesh.vertices,
                    "faces": mesh.faces,
                    "labels": labels,
                    "regionCount": region_count,
                    "channelCounts": channels,
                    "computeMs": compute_ms,
                }),
            );
            println!(
                "case {index}: {} faces, {region_count} regions, {compute_ms} ms [{partition_mode}]",
                mesh.faces.len(),
            );
        }
    }

    #[test]
    #[ignore = "uses the frozen operator study cases and independent project copies"]
    fn operator_reference_projects() {
        use crate::export::threemf::{write_project_3mf, ProjectPlate, ProjectWritePurpose};
        use crate::threemf::paint_groups::{GroupLayer, PaintGroup, PaintGroups};
        use std::{fs, path::PathBuf};

        #[derive(Deserialize)]
        struct Trial {
            geometry: PathBuf,
            labels: PathBuf,
            names: Vec<String>,
            project: PathBuf,
            final_labels: Option<PathBuf>,
            #[serde(default, rename = "paintGroups")]
            paint_groups: Vec<PaintGroup>,
            #[serde(rename = "paintGroupsReadback")]
            paint_groups_readback: Option<PathBuf>,
            #[serde(default, rename = "paintFamilies")]
            paint_families: Vec<PaintGroup>,
            #[serde(rename = "paintFamiliesReadback")]
            paint_families_readback: Option<PathBuf>,
            #[serde(rename = "segmentsReadback")]
            segments_readback: Option<PathBuf>,
        }
        #[derive(Deserialize)]
        struct Geometry {
            vertices: Vec<[f32; 3]>,
            faces: Vec<[u32; 3]>,
        }
        let path = std::env::var_os("CYM_OPERATOR_TRIALS").expect("operator trials path");
        let trials: Vec<Trial> = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
        let progress = |_, _: &str| {};
        for trial in trials {
            let geometry: Geometry = serde_json::from_slice(&fs::read(trial.geometry).unwrap()).unwrap();
            let mut mesh = MeshModel::new();
            mesh.vertices = geometry.vertices;
            mesh.faces = geometry.faces;
            if trial.final_labels.is_none() {
                // The trial starts with the saved candidate labels on a color-neutral mesh.
                mesh.segment_labels = serde_json::from_slice(&fs::read(&trial.labels).unwrap()).unwrap();
                assert_eq!(mesh.segment_labels.len(), mesh.faces.len());
                for (i, name) in trial.names.iter().enumerate() {
                    mesh.segment_names.insert((i + 1) as u32, name.clone());
                }
                if !trial.paint_groups.is_empty() {
                    mesh.paint_groups = Some(PaintGroups::seal(&mesh, trial.paint_groups).unwrap());
                }
                if !trial.paint_families.is_empty() {
                    mesh.paint_families = Some(PaintGroups::seal(&mesh, trial.paint_families).unwrap());
                }
                mesh.init_default_colors();
                mesh.compute_bbox();
                mesh.rebuild_segments();
                let plate = ProjectPlate { name: "分区复核".into(), mesh: &mesh };
                write_project_3mf(&[plate], 0, &trial.project, None, None,
                    ProjectWritePurpose::EngineeringSave, &progress).unwrap();
            }
            let saved = crate::threemf::load_plate(&trial.project, 0, &progress).unwrap().mesh;
            assert_eq!(saved.faces, mesh.faces, "operator study requires the original face ordinals");
            assert_eq!(saved.vertices.len(), mesh.vertices.len());
            for (a, b) in saved.vertices.iter().zip(&mesh.vertices) {
                assert!(a.iter().zip(b).all(|(x, y)| (x - y).abs() < 0.0001));
            }
            if let Some(out) = trial.final_labels {
                serde_json::to_writer(fs::File::create(out).unwrap(), &saved.segment_labels).unwrap();
            } else {
                assert_eq!(saved.segment_labels, mesh.segment_labels);
                assert_eq!(saved.segment_names, mesh.segment_names);
                for layer in GroupLayer::ALL {
                    assert_eq!(saved.active_group_layer(layer).map(PaintGroups::groups),
                        mesh.active_group_layer(layer).map(PaintGroups::groups));
                }
            }
            if let Some(out) = trial.segments_readback {
                let mut rows: Vec<_> = saved.segments.values().collect();
                rows.sort_by_key(|s| s.id);
                serde_json::to_writer(fs::File::create(out).unwrap(), &rows).unwrap();
            }
            for (layer, out) in GroupLayer::ALL.into_iter().zip([trial.paint_groups_readback, trial.paint_families_readback]) {
                if let Some(out) = out {
                    let groups = saved.active_group_layer(layer).map(PaintGroups::groups).unwrap_or_default();
                    serde_json::to_writer(fs::File::create(out).unwrap(), groups).unwrap();
                }
            }
        }
    }

    fn tiny_mesh() -> MeshModel {
        let mut m = MeshModel::new();
        m.vertices = vec![
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
        ];
        m.faces = vec![[0, 1, 2], [0, 2, 3], [0, 3, 1], [1, 3, 2]];
        m.compute_normals();
        m.build_adjacency();
        m
    }

    #[test]
    fn reset_mesh_state_neutralises_everything() {
        let mut m = tiny_mesh();
        // Simulate a fully painted, multi-region state.
        m.face_colors = vec![[255, 0, 0, 255]; 4];
        m.segment_labels = vec![1, 2, 2, 1];
        m.segments.insert(
            1,
            Segment {
                id: 1,
                name: "Left arm".to_string(),
                color: None,
                face_count: 2,
                paint_group: None,
                paint_family: None,
            },
        );
        m.segment_names.insert(1, "Left arm".to_string());

        reset_mesh_state(&mut m);

        assert!(
            m.face_colors.iter().all(|c| *c == DEFAULT_FACE_COLOR),
            "face colours must return to neutral grey"
        );
        assert!(
            m.segment_labels.iter().all(|&l| l == 0),
            "all labels must be zeroed"
        );
        assert!(m.segments.is_empty(), "segments map must be cleared");
        assert!(m.segment_names.is_empty(), "segment names must be cleared");
    }
}
