use serde::{Deserialize, Serialize};
use tauri::{ipc::Response, State};

use super::mesh::{mesh_response, mesh_response_with_details, AppState};
use super::workspace::Workspace;
use crate::mesh::model::{MANUAL_SEGMENT_OFFSET, MAX_SEGMENT_NAME_CHARS};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ReferenceRegion {
    name: String,
    face_indices: Vec<u32>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Binding {
    revision: u64,
    hidden_labels: Vec<u32>,
}

#[tauri::command]
pub(crate) async fn begin_reference(
    tab_id: u64,
    state: State<'_, AppState>,
) -> Result<Response, String> {
    let ws = state.workspace.lock().map_err(|e| e.to_string())?;
    let revision = binding(&ws, tab_id)?;
    let index = ws.validate_active(tab_id)?;
    let mesh = ws.tabs[index].mesh.as_ref().ok_or("No mesh loaded")?;
    let details = Binding {
        revision,
        hidden_labels: mesh.hidden_labels.iter().copied().collect(),
    };
    let dto = ws.dto()?;
    drop(ws);
    mesh_response_with_details(dto, Some(details))
}

fn binding(ws: &Workspace, tab: u64) -> Result<u64, String> {
    let index = ws.validate_active(tab)?;
    ws.ensure_idle()?;
    let mesh = ws.tabs[index].mesh.as_ref().ok_or("No mesh loaded")?;
    if mesh.faces.is_empty() || mesh.segment_labels.len() != mesh.faces.len() {
        return Err("The target has no editable face labels".into());
    }
    Ok(ws.edit_revision)
}

fn commit_regions(
    ws: &mut Workspace,
    tab: u64,
    revision: u64,
    regions: &[ReferenceRegion],
) -> Result<(), String> {
    if binding(ws, tab)? != revision {
        return Err("The model changed. Generate a new preview before applying regions.".into());
    }
    let index = ws.validate_active(tab)?;
    let slot = &mut ws.tabs[index];
    let mesh = slot.mesh.as_mut().ok_or("No mesh loaded")?;
    if regions.is_empty() || regions.len() > mesh.faces.len() {
        return Err("Select at least one nonempty region".into());
    }
    let mut seen = vec![false; mesh.faces.len()];
    let mut previous = Vec::new();
    for region in regions {
        if region.name.trim().is_empty()
            || region.name.trim().chars().count() > MAX_SEGMENT_NAME_CHARS
        {
            return Err("The candidate needs a valid region name".into());
        }
        if region.face_indices.is_empty() {
            return Err("The candidate covers no faces".into());
        }
        for &face in &region.face_indices {
            let i = face as usize;
            let label = *mesh
                .segment_labels
                .get(i)
                .ok_or("Candidate face is outside the model")?;
            if mesh.hidden_labels.contains(&label) {
                return Err("The candidate includes a hidden region".into());
            }
            if std::mem::replace(&mut seen[i], true) {
                return Err("Candidate regions contain overlapping faces".into());
            }
            previous.push((face, label));
        }
    }
    // Imported projects can supply labels near the integer limit. Reserve room
    // for both the new labels and the allocator's next unused high-water mark.
    let max_live = mesh.segment_labels.iter().copied().max().unwrap_or(0);
    let next = max_live
        .saturating_add(1)
        .max(mesh.next_manual_label)
        .max(MANUAL_SEGMENT_OFFSET);
    if ((u32::MAX - next) as usize) < regions.len() {
        return Err("There are no unused region labels left".into());
    }
    mesh.history.try_record_region_labels(previous)?;
    for region in regions {
        let label = mesh.alloc_manual_label();
        mesh.segment_names
            .insert(label, region.name.trim().to_owned());
        for &face in &region.face_indices {
            mesh.segment_labels[face as usize] = label;
        }
    }
    mesh.rebuild_segments();
    slot.dirty = true;
    slot.color_histogram = None;
    ws.bump_revision();
    Ok(())
}

#[tauri::command]
pub(crate) async fn apply_reference_regions(
    tab_id: u64,
    revision: u64,
    regions: Vec<ReferenceRegion>,
    state: State<'_, AppState>,
) -> Result<Response, String> {
    let mut ws = state.workspace.lock().map_err(|e| e.to_string())?;
    commit_regions(&mut ws, tab_id, revision, &regions)?;
    let dto = ws.dto()?;
    drop(ws);
    mesh_response(dto)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mesh::model::MeshModel;

    fn fixture() -> (Workspace, u64) {
        let mut mesh = MeshModel::new();
        mesh.vertices = vec![[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [0., 0., 1.]];
        mesh.faces = vec![[0, 1, 2], [0, 3, 1], [0, 2, 3], [1, 3, 2]];
        mesh.init_default_colors();
        mesh.face_colors[0] = [12, 34, 56, 255];
        mesh.segment_labels = vec![7, 8, 7, 7];
        mesh.segment_names.insert(7, "Existing".into());
        mesh.rebuild_segments();
        let mut ws = Workspace::new();
        let tab = ws.append(mesh, "Target".into()).unwrap();
        ws.tabs[0].dirty = false;
        (ws, tab)
    }

    fn region(name: &str, faces: &[u32]) -> ReferenceRegion {
        ReferenceRegion {
            name: name.into(),
            face_indices: faces.into(),
        }
    }

    #[test]
    fn two_candidates_share_one_undo_and_preserve_existing_paint_and_names() {
        let (mut ws, tab) = fixture();
        let revision = binding(&ws, tab).unwrap();
        let regions = [region("左眼圈", &[0]), region("右眼圈", &[2, 3])];
        commit_regions(&mut ws, tab, revision, &regions).unwrap();
        assert!(commit_regions(&mut ws, tab, revision, &regions).is_err());
        assert!(ws.tabs[0].dirty);
        let mesh = ws.tabs[0].mesh.as_mut().unwrap();
        let labels = mesh.segment_labels.clone();
        assert_ne!(labels[0], labels[2]);
        assert_eq!(labels[2], labels[3]);
        assert_eq!(labels[1], 8);
        assert_eq!(mesh.segments[&labels[0]].name, "左眼圈");
        assert_eq!(mesh.history.undo_depth(), 1);
        assert_eq!(mesh.face_colors[0], [12, 34, 56, 255]);
        mesh.seek_edit(0).unwrap();
        mesh.rebuild_segments();
        assert_eq!(mesh.segment_labels, [7, 8, 7, 7]);
        assert_eq!(mesh.segments[&7].name, "Existing");
        mesh.seek_edit(1).unwrap();
        mesh.rebuild_segments();
        assert_eq!(mesh.segment_labels, labels);
        assert_eq!(mesh.segments[&labels[3]].name, "右眼圈");
    }

    #[test]
    fn invalid_later_candidate_rejects_the_whole_edit() {
        for second in [
            region("B", &[0, 2]),
            region("B", &[4]),
            region("B", &[1]),
            region("B", &[]),
            region(" ", &[3]),
        ] {
            let (mut ws, tab) = fixture();
            ws.tabs[0].mesh.as_mut().unwrap().hidden_labels.insert(8);
            let revision = binding(&ws, tab).unwrap();
            assert!(commit_regions(&mut ws, tab, revision, &[region("A", &[0]), second]).is_err());
            let mesh = ws.tabs[0].mesh.as_ref().unwrap();
            assert_eq!(mesh.history.undo_depth(), 0);
            assert_eq!(mesh.segment_labels, [7, 8, 7, 7]);
            assert_eq!(mesh.segment_names.len(), 1);
            assert_eq!(ws.edit_revision, revision);
            assert!(!ws.tabs[0].dirty);
        }
    }

    #[test]
    fn returning_to_source_plate_does_not_revive_preview() {
        let (mut ws, tab) = fixture();
        let revision = binding(&ws, tab).unwrap();
        let other = ws.append(MeshModel::new(), "Other".into()).unwrap();
        assert!(binding(&ws, tab).is_err());
        assert!(ws.validate_active(other).is_ok());
        ws.switch(tab).unwrap();
        assert!(commit_regions(&mut ws, tab, revision, &[region("A", &[0])]).is_err());
        assert_eq!(ws.tabs[0].mesh.as_ref().unwrap().history.undo_depth(), 0);
    }

    #[test]
    fn project_roundtrip_preserves_editable_candidates_and_previous_membership() {
        use crate::export::threemf::{write_project_3mf, ProjectPlate, ProjectWritePurpose};
        let (mut ws, tab) = fixture();
        let revision = binding(&ws, tab).unwrap();
        commit_regions(
            &mut ws,
            tab,
            revision,
            &[region("左眼圈", &[0]), region("右眼圈", &[2, 3])],
        )
        .unwrap();
        let mesh = ws.tabs[0].mesh.as_ref().unwrap();
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("regions.3mf");
        write_project_3mf(
            &[ProjectPlate {
                name: "Panda".into(),
                mesh,
            }],
            0,
            &path,
            None,
            None,
            ProjectWritePurpose::EngineeringSave,
            &|_, _| {},
        )
        .unwrap();
        let imported = crate::threemf::load_plate(&path, 0, &|_, _| {}).unwrap();
        let mut loaded = imported.mesh;
        assert_eq!(loaded.segment_labels, mesh.segment_labels);
        assert_eq!(loaded.face_colors, mesh.face_colors);
        assert_eq!(loaded.segments[&loaded.segment_labels[2]].name, "右眼圈");
        assert_eq!(loaded.history.undo_depth(), 1);
        loaded.seek_edit(0).unwrap();
        loaded.rebuild_segments();
        assert_eq!(loaded.segment_labels, [7, 8, 7, 7]);
        assert_eq!(loaded.segments[&7].name, "Existing");
        loaded.seek_edit(1).unwrap();
        loaded.rebuild_segments();
        assert_eq!(loaded.segments[&loaded.segment_labels[0]].name, "左眼圈");
    }

    #[test]
    fn insufficient_history_space_keeps_labels_and_redo() {
        use crate::mesh::history::{History, OpKind};
        let (mut ws, tab) = fixture();
        let mesh = ws.tabs[0].mesh.as_mut().unwrap();
        mesh.history = History::with_limits(4, 1);
        mesh.history
            .record(OpKind::Paint, None, &[(0, mesh.face_colors[0])], &[]);
        mesh.seek_edit(0).unwrap();
        let revision = ws.edit_revision;
        assert!(commit_regions(&mut ws, tab, revision, &[region("右眼圈", &[0])]).is_err());
        let mesh = ws.tabs[0].mesh.as_ref().unwrap();
        assert!(mesh.history.can_redo());
        assert_eq!(mesh.segment_labels, [7, 8, 7, 7]);
        assert_eq!(ws.edit_revision, revision);
    }
}
