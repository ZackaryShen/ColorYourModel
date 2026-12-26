use super::{mesh::AppState, texture_jobs::TextureJobs};
use crate::mesh::model::MeshModel;
use crate::segment::{
    postprocess::split_while,
    resegment::{classify_region, region_geometry},
    sdf::orient_faces_while,
    SegmentationAlgorithm,
};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
};
use tauri::State;

const SELECTION_LIMIT: usize = 250_000;
const CANCELLED: &str = "Preview closed";

// This lock is independent of the plate. Escape must not queue behind a long walk.
#[derive(Default)]
pub(crate) struct PreviewJobs {
    active: Mutex<TextureJobs<()>>,
    lane: Arc<tokio::sync::Mutex<()>>,
}

impl PreviewJobs {
    fn start(&self, id: u64) -> Result<Arc<AtomicBool>, String> {
        self.active
            .lock()
            .map_err(|_| CANCELLED)?
            .start(id)
            .map_err(|_| CANCELLED.to_owned())
    }

    fn cancel(&self, id: u64) {
        if let Ok(mut jobs) = self.active.lock() {
            jobs.cancel(id);
        }
    }
}

#[tauri::command]
pub(crate) fn cancel_region_preview(job_id: u64, jobs: State<'_, PreviewJobs>) {
    jobs.cancel(job_id);
}

fn selected_faces(mesh: &MeshModel, label: u32) -> Result<Vec<u32>, String> {
    let selected: Vec<_> = mesh
        .segment_labels
        .iter()
        .enumerate()
        .filter_map(|(i, &id)| (id == label).then_some(i as u32))
        .take(SELECTION_LIMIT + 1)
        .collect();
    if selected.len() > SELECTION_LIMIT {
        return Err("preview_limit".into());
    }
    if selected.is_empty() || mesh.segment_labels.len() != mesh.faces.len() {
        return Err("Missing preview region".into());
    }
    Ok(selected)
}

fn crease_preview(
    mesh: &MeshModel,
    faces: &[u32],
    angle: f32,
    cancelled: impl Fn() -> bool,
) -> Result<Vec<u32>, String> {
    if !angle.is_finite() || angle <= 0.0 {
        return Err("Invalid crease threshold".into());
    }
    // Orient across the original shell first. Cropping it can flip concavity.
    let mut normals = Vec::with_capacity(mesh.faces.len());
    for (index, normal) in mesh.face_normals().enumerate() {
        if index & 4095 == 0 && cancelled() {
            return Err(CANCELLED.into());
        }
        normals.push(normal);
    }
    let normals = orient_faces_while(mesh, normals, &cancelled).ok_or(CANCELLED)?;
    let parts = split_while(
        mesh,
        &mesh.segment_labels,
        Some((&normals, angle)),
        faces.iter().map(|&f| f as usize),
        cancelled,
    )
    .ok_or(CANCELLED)?;
    let labels: Vec<_> = faces.iter().map(|&f| parts[f as usize]).collect();
    if labels.windows(2).all(|x| x[0] == x[1]) {
        return Err("no crease above threshold".into());
    }
    Ok(labels)
}

#[tauri::command]
pub async fn preview_region_cut(
    label: u32,
    angle: f32,
    algorithm: Option<SegmentationAlgorithm>,
    tab_id: u64,
    job_id: Option<u64>,
    jobs: State<'_, PreviewJobs>,
    state: State<'_, AppState>,
) -> Result<Vec<u32>, String> {
    let stop = job_id
        .map(|id| jobs.start(id))
        .transpose()?
        .unwrap_or_default();
    // Some segmentation algorithms cannot stop mid-pass. Keep only one
    // working mesh and check queued requests before taking the plate lock.
    let permit = jobs.lane.clone().lock_owned().await;
    if stop.load(Ordering::Relaxed) {
        return Err(CANCELLED.into());
    }
    let state = AppState {
        workspace: state.workspace.clone(),
    };
    tauri::async_runtime::spawn_blocking(move || {
        let _permit = permit;
        let cancelled = || stop.load(Ordering::Relaxed);
        let guard = state.lock_mesh(tab_id)?;
        if cancelled() {
            return Err(CANCELLED.into());
        }
        let mesh = guard.as_ref().ok_or("No mesh loaded")?;
        let faces = selected_faces(mesh, label)?;
        let Some(algorithm) = algorithm else {
            return crease_preview(mesh, &faces, angle, cancelled);
        };
        let mut sub = region_geometry(mesh, &faces);
        drop(guard);
        if cancelled() {
            return Err(CANCELLED.into());
        }
        classify_region(&mut sub, &algorithm, &|_, _| {}, || {
            if cancelled() {
                Err(CANCELLED.into())
            } else {
                Ok(())
            }
        })?;
        Ok(sub.segment_labels)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[test]
fn cancelled_classification_does_not_start_another_stage() {
    let mut mesh = MeshModel::new();
    mesh.vertices = vec![[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]];
    mesh.faces = vec![[0, 1, 2]];
    let algorithm = SegmentationAlgorithm::Dihedral {
        angle_threshold: 30.,
    };
    let result = classify_region(&mut mesh, &algorithm, &|_, _| {}, || Err(CANCELLED.into()));
    assert_eq!(result.unwrap_err(), CANCELLED);
    assert_eq!(mesh.normals.len(), 1);
    assert_eq!(mesh.face_adjacency.node_count(), 0);
}

#[test]
fn preview_limit_applies_to_the_region_and_not_the_plate() {
    let mut mesh = MeshModel::new();
    mesh.vertices = vec![[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]];
    mesh.faces = vec![[0, 1, 2]; SELECTION_LIMIT + 2];
    mesh.segment_labels = vec![3; mesh.faces.len()];
    mesh.segment_labels[SELECTION_LIMIT] = 8;
    let selected = selected_faces(&mesh, 8).unwrap();
    assert_eq!(selected, [SELECTION_LIMIT as u32]);
    assert_eq!(region_geometry(&mesh, &selected).faces.len(), 1);
    assert_eq!(selected_faces(&mesh, 3).unwrap_err(), "preview_limit");
    assert!(selected_faces(&mesh, 4).is_err());
}

#[test]
fn preview_matches_split_with_an_adjacent_region_of_opposite_winding() {
    use crate::segment::split::{split_segment, SplitMethod};
    let mut mesh = MeshModel::new();
    mesh.vertices = vec![
        [0., 0., 0.],
        [1., 0., 0.],
        [0., 1., 0.],
        [0., 0., 1.],
        [1., 1., 0.],
    ];
    mesh.faces = vec![[1, 2, 4], [0, 1, 2], [1, 0, 3]];
    mesh.segment_labels = vec![2, 1, 1];
    mesh.build_adjacency();
    mesh.rebuild_segments();
    let regions = selected_faces(&mesh, 1).unwrap();
    let preview = crease_preview(&mesh, &regions, 70., || false);
    let split = split_segment(&mut mesh, 1, &SplitMethod::Crease { threshold_deg: 70. });
    assert_eq!(preview.is_ok(), split.is_ok());
    assert_eq!(mesh.segment_labels[0], 2);
    assert_eq!(
        preview.is_ok(),
        mesh.segment_labels[1] != mesh.segment_labels[2]
    );
}

#[test]
fn region_preview_uses_real_crease_and_leaves_labels_and_history_untouched() {
    let mut mesh = MeshModel::new();
    mesh.vertices = vec![[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [0., 0., 1.]];
    mesh.faces = vec![[0, 1, 2], [1, 0, 3]];
    mesh.segment_labels = vec![0, 0];
    mesh.build_adjacency();
    let labels = crease_preview(&mesh, &[0, 1], 30., || false).unwrap();
    assert_ne!(labels[0], labels[1]);
    assert_eq!(mesh.segment_labels, vec![0, 0]);
    assert_eq!(mesh.history.undo_depth(), 0);
}

#[test]
fn cancelled_orientation_stops_before_traversing_the_plate() {
    use std::cell::Cell;
    let mut mesh = MeshModel::new();
    mesh.faces = vec![[0, 1, 2]; 12_000];
    mesh.vertices = vec![[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]];
    mesh.segment_labels = vec![0; mesh.faces.len()];
    let checks = Cell::new(0usize);
    let normals = mesh.face_normals().collect();
    let cancelled = || {
        checks.set(checks.get() + 1);
        checks.get() >= 2
    };
    assert!(orient_faces_while(&mesh, normals, cancelled).is_none());
    assert_eq!(checks.get(), 2);
}

#[test]
fn preview_cancellation_is_independent_of_the_plate_lock() {
    use std::sync::atomic::Ordering;
    let registry = PreviewJobs::default();
    let first = registry.start(10).unwrap();
    registry.cancel(11);
    assert!(first.load(Ordering::Relaxed));
    assert!(registry.start(11).is_err());
    let live = registry.start(12).unwrap();
    registry.cancel(10);
    assert!(!live.load(Ordering::Relaxed));
}
