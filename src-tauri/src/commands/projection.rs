//! Preparing a projection never takes the editable model out of its plate.
use super::mesh::{mesh_response, mesh_response_with_details, AppState};
use super::texture_jobs::TextureJobs;
use super::workspace::Workspace;
use crate::mesh::model::MeshModel;
use crate::mesh::projection::{
    bake_projection, decode_projection_image, ProjectionInput, ProjectionParams,
};
use crate::mesh::texture::MAX_IMAGE_BYTES;
use image::RgbaImage;
use serde::{Deserialize, Serialize};
use std::io::Read;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
};
use tauri::{ipc::Response, State};

// Refinement can grow a coarse mesh up to this size. Dense input uses its
// existing topology, keeping previews and undo records proportional to the plate.
const PROJECTION_REFINEMENT_TARGET: usize = 200_000;

#[derive(Default)]
pub(crate) struct ProjectionState {
    source: Mutex<SourceCache>,
    jobs: Mutex<TextureJobs<Candidate>>,
}

#[derive(Default)]
struct SourceCache {
    generation: u64,
    image: Option<Arc<RgbaImage>>,
    loading: bool,
}

struct Candidate {
    tab: u64,
    revision: u64,
    source: u64,
    model: MeshModel,
    reuse_topology: bool,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) enum ImageSource {
    File(String),
    Preset(String),
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ProjectionPreview {
    palette: Vec<[u8; 3]>,
    covered: usize,
    warning: Option<String>,
}

fn preset_bytes(name: &str) -> Result<&'static [u8], String> {
    macro_rules! presets {
        ($($id:literal),+) => {
            match name {
                $($id => Ok(include_bytes!(concat!("../../../assets/projection/", $id, ".png"))),)+
                _ => Err("Unknown built-in material".into()),
            }
        };
    }
    presets!(
        "white-marble",
        "black-marble",
        "granite",
        "terrazzo",
        "oak",
        "walnut",
        "bamboo",
        "canvas",
        "leather"
    )
}

fn load_source(source: ImageSource) -> Result<RgbaImage, String> {
    let owned;
    let bytes = match source {
        ImageSource::File(path) => {
            let file = std::fs::File::open(path).map_err(|e| e.to_string())?;
            let mut data = Vec::new();
            file.take(MAX_IMAGE_BYTES as u64 + 1)
                .read_to_end(&mut data)
                .map_err(|e| e.to_string())?;
            if data.len() > MAX_IMAGE_BYTES {
                return Err("Image exceeds the 8 MiB file limit".into());
            }
            owned = data;
            owned.as_slice()
        }
        ImageSource::Preset(name) => preset_bytes(&name)?,
    };
    decode_projection_image(bytes)
}

#[tauri::command]
pub(crate) async fn load_projection_source(
    source_id: u64,
    source: ImageSource,
    projection: State<'_, ProjectionState>,
) -> Result<Response, String> {
    {
        let mut cache = projection.source.lock().map_err(|e| e.to_string())?;
        if source_id <= cache.generation {
            return Err("Image selection expired".into());
        }
        cache.generation = source_id;
        cache.loading = true;
        cache.image = None;
    }
    let image = tauri::async_runtime::spawn_blocking(move || load_source(source))
        .await
        .map_err(|e| e.to_string())??;
    let mut cache = projection.source.lock().map_err(|e| e.to_string())?;
    if source_id != cache.generation || !cache.loading {
        return Err("Image selection expired".into());
    }
    cache.loading = false;
    let image = Arc::new(image);
    cache.image = Some(image.clone());
    drop(cache);
    // Upload exactly the texels sampled in Rust. A browser JPEG/PNG decode can
    // apply different EXIF or color management to the original file.
    let mut bytes = Vec::with_capacity(8 + image.as_raw().len());
    bytes.extend_from_slice(&image.width().to_le_bytes());
    bytes.extend_from_slice(&image.height().to_le_bytes());
    bytes.extend_from_slice(image.as_raw());
    Ok(Response::new(bytes))
}

#[tauri::command]
pub(crate) fn release_projection_source(
    source_id: u64,
    projection: State<ProjectionState>,
) -> Result<(), String> {
    let mut cache = projection.source.lock().map_err(|e| e.to_string())?;
    if source_id >= cache.generation {
        // A late decode for the released generation must not repopulate the cache.
        cache.generation = source_id;
        cache.loading = false;
        cache.image = None;
    }
    Ok(())
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Binding {
    revision: u64,
    hidden_labels: Vec<u32>,
}

fn projection_mesh(ws: &Workspace, index: usize) -> Result<&MeshModel, String> {
    let mesh = ws.tabs[index].mesh.as_ref().ok_or("No mesh loaded")?;
    if mesh.history.undo_depth() >= mesh.history.max_depth() {
        return Err(format!(
            "The undo history is full ({} steps). This projection would discard an existing edit.",
            mesh.history.max_depth()
        ));
    }
    Ok(mesh)
}

#[tauri::command]
pub(crate) fn begin_projection(tab_id: u64, state: State<AppState>) -> Result<Response, String> {
    let ws = state.workspace.lock().map_err(|e| e.to_string())?;
    let index = ws.validate_active(tab_id)?;
    ws.ensure_idle()?;
    let mesh = projection_mesh(&ws, index)?;
    let details = Binding {
        revision: ws.edit_revision,
        hidden_labels: mesh.hidden_labels.iter().copied().collect(),
    };
    let dto = mesh.to_dto();
    drop(ws);
    mesh_response_with_details(dto, Some(details))
}

fn validate_binding(ws: &Workspace, tab: u64, revision: u64) -> Result<usize, String> {
    let index = ws.validate_active(tab)?;
    ws.ensure_idle()?;
    if ws.edit_revision != revision {
        return Err(
            "The plate changed. Reopen Image projection to preview the current model.".into(),
        );
    }
    Ok(index)
}

fn prepare_model(
    model: MeshModel,
    image: &RgbaImage,
    params: &ProjectionParams,
    cancelled: &AtomicBool,
) -> Result<(MeshModel, bool, Response), String> {
    use crate::mesh::model::ProjectionApplyError;
    let hidden: Vec<_> = model
        .segment_labels
        .iter()
        .map(|label| model.hidden_labels.contains(label))
        .collect();
    let input = ProjectionInput {
        vertices: &model.vertices,
        faces: &model.faces,
        face_colors: &model.face_colors,
        hidden: &hidden,
    };
    let initial_budget = model.faces.len().max(PROJECTION_REFINEMENT_TARGET);
    let mut budget = initial_budget;
    loop {
        let baked = bake_projection(&input, image, params, budget, cancelled)?;
        if cancelled.load(Ordering::Relaxed) {
            return Err("Projection cancelled".into());
        }
        let covered = baked.covered.iter().filter(|hit| **hit).count();
        match model.with_projection_cancellable(
            &baked.vertices,
            &baked.faces,
            &baked.parents,
            &baked.face_colors,
            &baked.covered,
            cancelled,
        ) {
            Ok((result, reuse_topology)) => {
                let converted = result.to_dto();
                let preview = ProjectionPreview {
                    palette: baked.palette,
                    covered,
                    warning: if budget < initial_budget {
                        Some("history".into())
                    } else {
                        baked.warning
                    },
                };
                return Ok((
                    result,
                    reuse_topology,
                    mesh_response_with_details(converted, Some(preview))?,
                ));
            }
            Err(ProjectionApplyError::HistoryBudget) if baked.previous_face_count.is_some() => {
                budget = baked.previous_face_count.unwrap();
            }
            Err(err) => return Err(err.to_string()),
        }
    }
}

#[tauri::command]
pub(crate) async fn prepare_projection(
    tab_id: u64,
    revision: u64,
    source_id: u64,
    job_id: u64,
    params: ProjectionParams,
    state: State<'_, AppState>,
    projection: State<'_, ProjectionState>,
) -> Result<Response, String> {
    let image = {
        let cache = projection.source.lock().map_err(|e| e.to_string())?;
        if cache.generation != source_id {
            return Err("Image selection expired".into());
        }
        cache.image.clone().ok_or("Image is not ready")?
    };
    let cancelled = projection
        .jobs
        .lock()
        .map_err(|e| e.to_string())?
        .start(job_id)?;
    let workspace = state.workspace.clone();
    let result = tauri::async_runtime::spawn_blocking(move || {
        let snapshot = {
            let ws = workspace.lock().map_err(|e| e.to_string())?;
            let index = validate_binding(&ws, tab_id, revision)?;
            if cancelled.load(Ordering::Relaxed) {
                return Err("Projection cancelled".into());
            }
            let mesh = projection_mesh(&ws, index)?;
            mesh.projection_snapshot()
        };
        prepare_model(snapshot, &image, &params, &cancelled)
    })
    .await
    .map_err(|e| e.to_string())
    .and_then(|v| v);
    let mut jobs = projection.jobs.lock().map_err(|e| e.to_string())?;
    match result {
        Ok((model, reuse_topology, preview)) => {
            jobs.publish(
                job_id,
                Candidate {
                    tab: tab_id,
                    revision,
                    source: source_id,
                    model,
                    reuse_topology,
                },
            )?;
            Ok(preview)
        }
        Err(e) => {
            jobs.cancel(job_id);
            Err(e)
        }
    }
}

#[tauri::command]
pub(crate) fn cancel_projection(
    job_id: u64,
    projection: State<ProjectionState>,
) -> Result<(), String> {
    projection
        .jobs
        .lock()
        .map_err(|e| e.to_string())?
        .cancel(job_id);
    Ok(())
}

#[tauri::command]
pub(crate) async fn apply_projection(
    job_id: u64,
    state: State<'_, AppState>,
    projection: State<'_, ProjectionState>,
) -> Result<Response, String> {
    let mut ws = state.workspace.lock().map_err(|e| e.to_string())?;
    let source = projection.source.lock().map_err(|e| e.to_string())?;
    let mut jobs = projection.jobs.lock().map_err(|e| e.to_string())?;
    let mut candidate = jobs.take_for_apply(job_id)?;
    let result = (|| {
        let index = validate_binding(&ws, candidate.tab, candidate.revision)?;
        if source.generation != candidate.source || source.image.is_none() {
            return Err("Image selection expired".into());
        }
        let tab = &mut ws.tabs[index];
        let prior = tab.mesh.as_mut().ok_or("No mesh loaded")?;
        jobs.complete_apply(job_id)?;
        if candidate.reuse_topology {
            candidate.model.reuse_projection_topology(prior);
        }
        tab.face_count = candidate.model.faces.len() as u32;
        tab.mesh = Some(candidate.model);
        tab.dirty = true;
        tab.color_histogram = None;
        ws.bump_revision();
        ws.dto()
    })();
    if result.is_err() {
        jobs.cancel(job_id);
    }
    drop(jobs);
    drop(source);
    drop(ws);
    mesh_response(result?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn plate_roundtrip_and_undo_cannot_revive_a_preview() {
        let mut ws = Workspace::new();
        let a = ws.append(MeshModel::new(), "A".into()).unwrap();
        let b = ws.append(MeshModel::new(), "B".into()).unwrap();
        ws.switch(a).unwrap();
        let revision = ws.edit_revision;
        assert!(validate_binding(&ws, a, revision).is_ok());
        ws.switch(b).unwrap();
        ws.switch(a).unwrap();
        assert!(validate_binding(&ws, a, revision).is_err());
        let revision = ws.edit_revision;
        ws.bump_revision();
        ws.bump_revision();
        assert!(validate_binding(&ws, a, revision).is_err());
    }
}
