use serde::{Deserialize, Serialize};
use tauri::{ipc::Response, State};

use super::mesh::{mesh_response, mesh_response_with_details, AppState};
use super::reference_assembly_registration::LockedAssemblyCamera;
use super::workspace::{SourcePlate, Workspace};
use crate::mesh::model::{MeshDataDto, MeshModel, MANUAL_SEGMENT_OFFSET, MAX_SEGMENT_NAME_CHARS};
use crate::threemf::{
    assembly_hints::{append_plate, assembly_placements},
    load_plate, ProjectLayout,
};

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
    #[serde(skip_serializing_if = "Option::is_none")]
    authored_assembly: Option<Vec<crate::threemf::assembly_hints::AuthoredPlacement>>,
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
        authored_assembly: mesh
            .authored_assembly
            .as_ref()
            .and_then(|hints| hints.for_mesh(mesh))
            .map(|placements| placements.to_vec()),
    };
    let dto = ws.dto()?;
    drop(ws);
    mesh_response_with_details(dto, Some(details))
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct AssemblyBinding {
    revision: u64,
    editable_faces: usize,
    original_objects: bool,
}

struct AssemblyPreview {
    mesh: MeshModel,
    unloaded_context: Vec<SourcePlate>,
    layout: Option<ProjectLayout>,
    editable_faces: usize,
}

fn snapshot_assembly(
    ws: &Workspace,
    tab_id: u64,
    revision: u64,
    original_objects: bool,
) -> Result<AssemblyPreview, String> {
    if binding(ws, tab_id)? != revision {
        return Err("The target view changed".into());
    }
    let tab = &ws.tabs[ws.validate_active(tab_id)?];
    let selected = tab.mesh.as_ref().ok_or("No mesh loaded")?;
    if original_objects {
        let mesh = crate::threemf::assembly_hints::object_space_preview(selected)?;
        return Ok(AssemblyPreview {
            editable_faces: mesh.faces.len(), mesh, unloaded_context: Vec::new(), layout: None,
        });
    }
    let mut mesh = MeshModel::new();
    append_plate(&mut mesh, selected, true)?;
    let editable_faces = mesh.faces.len();
    let mut unloaded_context = Vec::new();
    for neighbor in ws.tabs.iter().filter(|neighbor| neighbor.id != tab_id) {
        let (Some(source), Some(peer_source)) = (&tab.source, &neighbor.source) else {
            continue;
        };
        if source.path != peer_source.path {
            continue;
        }
        if let Some(peer) = &neighbor.mesh {
            if peer
                .authored_assembly
                .as_ref()
                .and_then(|hints| hints.for_mesh(peer))
                .is_some()
            {
                append_plate(&mut mesh, peer, false)?;
            }
        } else {
            unloaded_context.push(peer_source.clone());
        }
    }
    Ok(AssemblyPreview {
        mesh,
        unloaded_context,
        layout: ws.source_layout.clone(),
        editable_faces,
    })
}

impl AssemblyPreview {
    fn finish(mut self, tab_id: u64) -> Result<MeshDataDto, String> {
        // Inactive source plates supply neutral geometry only. They never enter
        // the active model or its history, and cannot contribute any editable faces.
        for source in self.unloaded_context {
            let progress = &|_, _: &str| {};
            let plate = match self.layout.as_ref() {
                Some(layout) if layout.applies_to(&source.path) => {
                    layout.load(&source.path, source.index, progress)?
                }
                Some(_) => return Err("The source assembly changed on disk".into()),
                None => load_plate(&source.path, source.index, progress)?,
            };
            if plate.mesh.authored_assembly.is_some() {
                append_plate(&mut self.mesh, &plate.mesh, false)?;
            }
        }
        self.mesh.compute_bbox();
        let mut dto = self.mesh.to_dto();
        dto.tab_id = tab_id;
        Ok(dto)
    }
}

#[tauri::command]
pub(crate) async fn reference_assembly(
    tab_id: u64,
    revision: u64,
    original_objects: Option<bool>,
    state: State<'_, AppState>,
) -> Result<Response, String> {
    let original_objects = original_objects.unwrap_or(false);
    let preview = {
        let ws = state.workspace.lock().map_err(|e| e.to_string())?;
        snapshot_assembly(&ws, tab_id, revision, original_objects)?
    };
    let editable_faces = preview.editable_faces;
    let dto = tauri::async_runtime::spawn_blocking(move || preview.finish(tab_id))
        .await
        .map_err(|error| error.to_string())??;
    let ws = state.workspace.lock().map_err(|e| e.to_string())?;
    if binding(&ws, tab_id)? != revision {
        return Err("The target view changed".into());
    }
    drop(ws);
    mesh_response_with_details(
        dto,
        Some(AssemblyBinding {
            revision,
            editable_faces,
            original_objects,
        }),
    )
}

fn material_meshes(
    ws: &Workspace,
    tab: u64,
    revision: u64,
) -> Result<(MeshModel, MeshModel), String> {
    let assembly = snapshot_assembly(ws, tab, revision, true)?.mesh;
    let active = ws.tabs[ws.validate_active(tab)?]
        .mesh
        .as_ref()
        .ok_or("No mesh loaded")?;
    Ok((plate_geometry(active), assembly))
}

fn plate_geometry(active: &MeshModel) -> MeshModel {
    let mut plate = MeshModel::new();
    plate.vertices.clone_from(&active.vertices);
    plate.faces.clone_from(&active.faces);
    plate
}

fn geometry_label_mesh(
    ws: &Workspace,
    tab_id: u64,
    revision: u64,
    local_only: bool,
) -> Result<MeshModel, String> {
    if binding(ws, tab_id)? != revision {
        return Err("The target view changed".into());
    }
    let active = ws.tabs[ws.validate_active(tab_id)?]
        .mesh
        .as_ref()
        .ok_or("No mesh loaded")?;
    if !active.hidden_labels.is_empty()
        && active
            .segment_labels
            .iter()
            .any(|label| active.hidden_labels.contains(label))
    {
        return Err("Show all faces before generating geometry labels".into());
    }
    // A local preview uses plate face indices directly, including on plain STL.
    if !local_only {
        assembly_placements(active, true)?;
    }
    Ok(plate_geometry(active))
}

#[tauri::command]
pub(crate) async fn grow_figure_regions(
    tab_id: u64,
    revision: u64,
    input: crate::segment::figure::FigureInput,
    state: State<'_, AppState>,
) -> Result<Vec<crate::segment::figure::FigurePatch>, String> {
    let mut plate = {
        let ws = state.workspace.lock().map_err(|e| e.to_string())?;
        if binding(&ws, tab_id)? != revision {
            return Err("The target view changed".into());
        }
        let mesh = ws.tabs[ws.validate_active(tab_id)?].mesh.as_ref().ok_or("No mesh loaded")?;
        if !mesh.hidden_labels.is_empty() {
            return Err("Show all faces before identifying a figure".into());
        }
        let mut plate = plate_geometry(mesh);
        plate.normals.clone_from(&mesh.normals);
        plate.face_adjacency.clone_from(&mesh.face_adjacency);
        plate
    };
    let patches = tauri::async_runtime::spawn_blocking(move || {
        if plate.face_adjacency.node_count() != plate.faces.len() {
            plate.build_adjacency();
        }
        if plate.normals.len() != plate.faces.len() {
            plate.compute_normals();
        }
        crate::segment::figure::grow(&plate, input)
    }).await.map_err(|e|e.to_string())??;
    let ws = state.workspace.lock().map_err(|e| e.to_string())?;
    if binding(&ws, tab_id)? != revision {
        return Err("The target view changed".into());
    }
    Ok(patches)
}

#[tauri::command]
pub(crate) async fn reference_geometry_labels(
    tab_id: u64,
    local_only: Option<bool>,
    revision: u64,
    state: State<'_, AppState>,
) -> Result<Vec<u32>, String> {
    let plate = {
        let ws = state.workspace.lock().map_err(|e| e.to_string())?;
        geometry_label_mesh(&ws, tab_id, revision, local_only.unwrap_or(false))?
    };
    let labels =
        tauri::async_runtime::spawn_blocking(move || super::reference_materials::geometry_labels(plate))
            .await
            .map_err(|error| error.to_string())??;
    let ws = state.workspace.lock().map_err(|e| e.to_string())?;
    if binding(&ws, tab_id)? != revision {
        return Err("The target view changed".into());
    }
    Ok(labels)
}

#[tauri::command]
pub(crate) async fn reference_photo_materials(
    tab_id: u64,
    revision: u64,
    image: String,
    state: State<'_, AppState>,
) -> Result<Vec<super::reference_materials::MaterialPatch>, String> {
    let (plate, assembly) = {
        let ws = state.workspace.lock().map_err(|e| e.to_string())?;
        material_meshes(&ws, tab_id, revision)?
    };
    let patches = tauri::async_runtime::spawn_blocking(move || {
        use base64::Engine;
        super::vision::validate_image(&image)?;
        let encoded = image
            .strip_prefix("data:image/png;base64,")
            .ok_or("Expected a PNG reference")?;
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(encoded)
            .map_err(|_| "Invalid PNG")?;
        let decoded = image::load_from_memory_with_format(&bytes, image::ImageFormat::Png)
            .map_err(|e| e.to_string())?;
        if decoded.width().max(decoded.height()) > 960 {
            return Err("Resize the reference before analysis".into());
        }
        super::reference_materials::suggestions(plate, assembly, &decoded.to_rgba8())
    })
    .await
    .map_err(|e| e.to_string())??;
    let ws = state.workspace.lock().map_err(|e| e.to_string())?;
    if binding(&ws, tab_id)? != revision {
        return Err("The target view changed".into());
    }
    Ok(patches)
}

fn source_photo_parity(
    path: &std::path::Path,
    images: &[String],
) -> Result<Vec<&'static str>, String> {
    use crate::threemf::assembly_hints::{model_gallery, GalleryResolution};

    use super::reference_assembly_pair::match_pair_origin;
    use super::reference_assembly_registration::PhotoParity;
    use super::reference_parity::{match_reference, ReferenceParity, ReferenceThumbnail};

    let originals = model_gallery(path, GalleryResolution::Preview)?;
    let gallery: Vec<_> = originals
        .iter()
        .filter_map(ReferenceThumbnail::from_image)
        .collect();
    images
        .iter()
        .map(|data| {
            super::vision::validate_image(data)?;
            let image = super::vision::decode_primary(data)?;
            Ok(match match_reference(&image, &gallery) {
                ReferenceParity::Direct(_) => "direct",
                ReferenceParity::Reflected(_) => "reflected",
                ReferenceParity::Unknown
                    if matches!(
                        match_pair_origin(&image, &originals),
                        Some((_, PhotoParity::Reflected))
                    ) =>
                {
                    "reflected"
                }
                ReferenceParity::Unknown => "unknown",
            })
        })
        .collect()
}

#[tauri::command]
pub(crate) async fn assembly_reference_parity(
    tab_id: u64,
    revision: u64,
    images: Vec<String>,
    state: State<'_, AppState>,
) -> Result<Vec<&'static str>, String> {
    if images.len() > 5 {
        return Err("Too many reference images".into());
    }
    let source = {
        let ws = state.workspace.lock().map_err(|e| e.to_string())?;
        if binding(&ws, tab_id)? != revision {
            return Err("The target view changed".into());
        }
        ws.tabs[ws.validate_active(tab_id)?]
            .source
            .as_ref()
            .map(|source| source.path.clone())
    };
    let Some(path) = source else {
        return Ok(vec!["unknown"; images.len()]);
    };
    let states = tauri::async_runtime::spawn_blocking(move || source_photo_parity(&path, &images))
        .await
        .map_err(|error| error.to_string())??;
    let ws = state.workspace.lock().map_err(|e| e.to_string())?;
    if binding(&ws, tab_id)? != revision {
        return Err("The target view changed".into());
    }
    Ok(states)
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RegisteredAssemblyWitness {
    start: u32,
    end: u32,
    image: usize,
    point: [f64; 2],
    color: String,
    confidence: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    compact_bounds: Option<[f64; 4]>,
    #[serde(skip_serializing_if = "Option::is_none")]
    recessed_top: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    source_region: Option<super::reference_assembly_registration::AssemblySourceRegion>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RegisteredAssemblyView {
    image: usize,
    toward_camera: [f64; 2],
}

#[derive(Serialize)]
struct RegisteredAssemblyRange {
    start: u32,
    end: u32,
    images: Vec<usize>,
}

#[derive(Default, Serialize)]
pub(crate) struct RegisteredAssemblyProof {
    witnesses: Vec<RegisteredAssemblyWitness>,
    viewpoints: Vec<RegisteredAssemblyView>,
    #[serde(rename = "compactRanges", skip_serializing_if = "Vec::is_empty")]
    compact_ranges: Vec<RegisteredAssemblyRange>,
    #[serde(rename = "sideRanges", skip_serializing_if = "Vec::is_empty")]
    side_ranges: Vec<RegisteredAssemblyRange>,
    #[serde(rename = "directImageSlots", skip_serializing_if = "Vec::is_empty")]
    direct_image_slots: Vec<usize>,
    #[serde(rename = "bracketReliefs", skip_serializing_if = "Vec::is_empty")]
    bracket_reliefs: Vec<super::reference_assembly_bracket::BracketReliefProof>,
}

fn assembly_witness(
    placement: &crate::threemf::assembly_hints::AuthoredPlacement,
    image: usize,
    point: [f64; 2],
    [r, g, b]: [u8; 3],
    confidence: f64,
) -> RegisteredAssemblyWitness {
    RegisteredAssemblyWitness {
        start: placement.first_face,
        end: placement.end_face,
        image,
        point,
        color: format!("#{r:02x}{g:02x}{b:02x}"),
        confidence,
        compact_bounds: None,
        recessed_top: None,
        source_region: None,
    }
}

fn assembly_part_center(mesh: &MeshModel, start: usize, end: usize) -> Option<[f32; 3]> {
    let faces = mesh.faces.get(start..end)?;
    if faces.is_empty() {
        return None;
    }
    let mut min = [f32::INFINITY; 3];
    let mut max = [f32::NEG_INFINITY; 3];
    for vertex in faces.iter().flatten() {
        let point = mesh.vertices.get(*vertex as usize)?;
        for axis in 0..3 {
            min[axis] = min[axis].min(point[axis]);
            max[axis] = max[axis].max(point[axis]);
        }
    }
    Some(std::array::from_fn(|axis| (min[axis] + max[axis]) * 0.5))
}

fn register_source_assembly(
    source: SourcePlate,
    layout: ProjectLayout,
    active_placements: Vec<crate::threemf::assembly_hints::AuthoredPlacement>,
    images: Vec<String>,
    camera: Option<LockedAssemblyCamera>,
) -> Result<RegisteredAssemblyProof, String> {
    register_source_assembly_mode(source, layout, active_placements, images, camera, false, false)
}

fn register_source_assembly_mode(
    source: SourcePlate,
    layout: ProjectLayout,
    active_placements: Vec<crate::threemf::assembly_hints::AuthoredPlacement>,
    images: Vec<String>,
    camera: Option<LockedAssemblyCamera>,
    local_relief: bool,
    certify_direct_origins: bool,
) -> Result<RegisteredAssemblyProof, String> {
    use std::collections::{HashMap, HashSet};

    use crate::threemf::assembly_hints::{model_gallery, GalleryResolution};

    use super::reference_assembly_badge::BadgeLock;
    use super::reference_assembly_bracket::{find_bracket_relief, find_chin_relief, BracketAssembly};
    use super::reference_assembly_pair::{
        certifies_direct_origin, match_direct_origin_mapping, match_pair_origin, AssemblyPair,
        PairAnchor, PairPhoto, PairPlacement,
    };
    use super::reference_assembly_registration::{
        recessed_assembly_top, AssemblyAnchor, AssemblyRegistration, PhotoParity, SideCrop,
    };
    use super::reference_parity::{match_reference, ReferenceParity, ReferenceThumbnail};

    // The matcher uses an orthographic view bank. Keep it off the UI thread and
    // reserve it for assemblies with an available, bounded authored context.
    const MAX_REGISTERED_FACES: usize = 250_000;
    if !layout.applies_to(&source.path) || !(2..=12).contains(&source.count) {
        return Ok(RegisteredAssemblyProof::default());
    }
    let locked_relief = local_relief && camera.is_some();
    let gallery_resolution = if locked_relief {
        GalleryResolution::LocalRelief
    } else {
        GalleryResolution::Preview
    };
    let gallery = model_gallery(&source.path, gallery_resolution)?;
    if gallery.is_empty() {
        return Ok(RegisteredAssemblyProof::default());
    }
    let thumbnails: Vec<_> = gallery
        .iter()
        .filter_map(ReferenceThumbnail::from_image)
        .collect();
    let mut archived_direct = HashMap::new();
    let photos = images
        .iter()
        .enumerate()
        .filter_map(|(index, image)| {
            super::vision::validate_image(image).ok()?;
            let pixels = super::vision::decode_primary(image).ok()?;
            match match_reference(&pixels, &thumbnails) {
                ReferenceParity::Direct(_) => Some((index + 1, pixels, true)),
                ReferenceParity::Unknown if !local_relief && active_placements.len() == 2 => {
                    let mapping = match_direct_origin_mapping(&pixels, &gallery);
                    if let Some(mapping) = mapping {
                        archived_direct.insert(index + 1, mapping);
                    }
                    Some((index + 1, pixels, mapping.is_some()))
                }
                ReferenceParity::Unknown => Some((index + 1, pixels, false)),
                ReferenceParity::Reflected(_) => None,
            }
        })
        .collect::<Vec<_>>();
    let holds_direct = photos.iter().any(|(_, _, direct)| *direct);
    if !locked_relief && (photos.is_empty() || (!holds_direct && photos.len() < 2 && camera.is_none())) {
        return Ok(RegisteredAssemblyProof::default());
    }

    let mut model = MeshModel::new();
    let mut owners = Vec::new();
    let mut seen = HashSet::new();
    let mut anchors = Vec::new();
    let mut targets = Vec::new();
    let mut pair_placements = Vec::new();
    let mut active_range = None;
    let check_single_side =
        !local_relief && holds_direct && photos.len() == 1 && active_placements.len() >= 2;
    for index in 0..source.count as usize {
        let original = layout.load(&source.path, index, &|_, _| {})?.mesh;
        let Some(placements) = original
            .authored_assembly
            .as_ref()
            .and_then(|hints| hints.for_mesh(&original))
        else {
            return Ok(RegisteredAssemblyProof::default());
        };
        let active = index == source.index;
        if active && placements != active_placements {
            return Ok(RegisteredAssemblyProof::default());
        }
        if model.faces.len() + original.faces.len() > MAX_REGISTERED_FACES {
            return Ok(RegisteredAssemblyProof::default());
        }
        for placement in placements {
            let id = placement.object_id;
            if !seen.insert(id) {
                return Ok(RegisteredAssemblyProof::default());
            }
            let length = (placement.end_face - placement.first_face) as usize;
            owners.resize(owners.len() + length, id);
            if active {
                targets.push(id);
            } else {
                let mut colors = HashMap::<[u8; 3], usize>::new();
                let Some(source_colors) = original
                    .face_colors
                    .get(placement.first_face as usize..placement.end_face as usize)
                else {
                    return Ok(RegisteredAssemblyProof::default());
                };
                for [r, g, b, a] in source_colors {
                    if *a != 0 {
                        *colors.entry([*r, *g, *b]).or_default() += 1;
                    }
                }
                if let Some((rgb, count)) =
                    colors.into_iter().max_by_key(|&(rgb, count)| (count, rgb))
                {
                    if count * 4 >= length * 3 {
                        anchors.push(AssemblyAnchor { owner_id: id, rgb });
                    }
                }
            }
        }
        let offset = model.faces.len();
        append_plate(&mut model, &original, active)?;
        if active {
            active_range = Some(offset..model.faces.len());
        }
        if photos.len() >= 2 || check_single_side {
            for placement in placements {
                if let Some(center) = assembly_part_center(
                    &model,
                    offset + placement.first_face as usize,
                    offset + placement.end_face as usize,
                ) {
                    pair_placements.push(PairPlacement {
                        owner_id: placement.object_id,
                        sibling_group: index as u32 + 1,
                        center,
                    });
                }
            }
        }
    }
    if !layout.applies_to(&source.path) {
        return Ok(RegisteredAssemblyProof::default());
    }
    let placements: HashMap<_, _> = active_placements.iter().map(|p| (p.object_id, p)).collect();
    let mut witnesses = Vec::new();
    let mut viewpoints = Vec::new();
    let mut compact_ranges = Vec::new();
    let mut side_ranges = Vec::new();
    let mut paired_origins = HashSet::new();
    let mut established = HashSet::new();
    let pair_matcher = if !pair_placements.is_empty() {
        let pair_anchors: Vec<_> = anchors
            .iter()
            .map(|anchor| PairAnchor {
                owner_id: anchor.owner_id,
                rgb: anchor.rgb,
            })
            .collect();
        AssemblyPair::new(&pair_placements, &targets, &pair_anchors).ok()
    } else {
        None
    };
    if holds_direct {
        if let Ok(registration) =
            AssemblyRegistration::new(&model.vertices, &model.faces, &owners, &targets, &anchors)
        {
            for (slot, image, direct) in &photos {
                if !direct {
                    continue;
                }
                let side = pair_matcher.as_ref().filter(|_| check_single_side)
                    .and_then(|matcher| matcher.registered_side(image, *slot, &gallery));
                let side_placement = side.as_ref().and_then(|side| placements.get(&side.owner_id));
                if let Some(placement) = side_placement {
                    side_ranges.push(RegisteredAssemblyRange {
                        start: placement.first_face,
                        end: placement.end_face,
                        images: vec![*slot],
                    });
                }
                let observed = side.and_then(|side| side.observed_crop);
                let side_crop = observed.as_ref().map(|c| SideCrop {
                    owner_id: c.owner_id,
                    point: c.point,
                    bounds: c.bounds,
                });
                let mapping = archived_direct.get(slot);
                let mut proof = registration.register_photo(
                    image,
                    PhotoParity::Direct,
                    side_crop,
                    !local_relief,
                    mapping.is_some(),
                );
                if proof.as_ref().is_none_or(|evidence| {
                    evidence.parts.is_empty() && evidence.side_crop_overlap.is_none()
                }) {
                    if let Some(mapped) = mapping.and_then(|mapping| {
                        registration.register_archived_side(
                            image,
                            gallery.get(mapping.gallery_index)?,
                            mapping.scale,
                            mapping.offset,
                        )
                    }) {
                        proof = Some(mapped);
                    }
                }
                let Some(proof) = proof else {
                    continue;
                };
                viewpoints.push(RegisteredAssemblyView {
                    image: *slot,
                    toward_camera: proof.toward_camera,
                });
                for evidence in proof.parts {
                    let Some(placement) = placements.get(&evidence.owner_id) else {
                        continue;
                    };
                    if side_placement.is_some_and(|side| side.object_id == evidence.owner_id) {
                        continue;
                    }
                    let mut witness = assembly_witness(
                        placement,
                        *slot,
                        evidence.point,
                        evidence.rgb,
                        evidence.overlap,
                    );
                    if !local_relief {
                        witness.source_region = Some(evidence.source_region);
                    }
                    witnesses.push(witness);
                    established.insert(evidence.owner_id);
                }
                if let (Some(placement), Some(evidence), Some(overlap)) =
                    (side_placement, observed, proof.side_crop_overlap)
                {
                    witnesses.push(assembly_witness(
                        placement, *slot, evidence.point, evidence.rgb, overlap,
                    ));
                    established.insert(evidence.owner_id);
                }
            }
        }
    }
    if photos.len() >= 2 && established.len() < targets.len() {
        if let Some(matcher) = pair_matcher {
            let verified: Vec<_> = photos
                .iter()
                .filter_map(|(slot, image, _)| {
                    let (origin_id, parity) = match_pair_origin(image, &gallery)?;
                    (parity == PhotoParity::Direct).then_some(PairPhoto {
                        image,
                        source_slot: *slot,
                        origin_id,
                        parity,
                    })
                })
                .collect();
            paired_origins.extend(verified.iter().map(|photo| photo.source_slot));
            for evidence in matcher.match_photos(&verified) {
                let Some(placement) = placements.get(&evidence.owner_id) else {
                    continue;
                };
                if !established.contains(&evidence.owner_id) {
                    witnesses.push(assembly_witness(
                        placement,
                        evidence.source_slot,
                        evidence.point,
                        evidence.rgb,
                        1.0 - evidence.hue_distance / 180.0,
                    ));
                    established.insert(evidence.owner_id);
                }
            }
        }
    }
    if !local_relief && !witnesses.is_empty() {
        let top = recessed_assembly_top(&model.vertices, &model.faces, &owners, &targets);
        if let Some(placement) = top.and_then(|id| placements.get(&id)) {
            for witness in &mut witnesses {
                if witness.start == placement.first_face && witness.end == placement.end_face {
                    witness.recessed_top = Some(true);
                }
            }
        }
    }
    if let Some(camera) = camera.filter(|_| !local_relief && established.len() < targets.len()) {
        let anchor_materials: Vec<_> = anchors
            .iter()
            .map(|anchor| (anchor.owner_id, anchor.rgb))
            .collect();
        let isolated_owners: Vec<_> = targets
            .iter()
            .copied()
            .chain(anchors.iter().map(|anchor| anchor.owner_id))
            .collect();
        if let Some((raster, isolated)) =
            camera.rasterize(&model.vertices, &model.faces, &owners, &isolated_owners)
        {
            if let Some(locked) = BadgeLock::from_raster(
                [camera.width, camera.height],
                &raster,
                &isolated,
                &targets,
                &anchor_materials,
            ) {
                if let Some(placement) = placements.get(&locked.owner_id()) {
                    // The lock marks the compact mesh even when its local source is unverified.
                    // Scope that distinction to author photographs rather than new reference colors.
                    let images: Vec<_> = photos
                        .iter()
                        .filter_map(|(slot, photo, direct)| {
                            (*direct
                                || paired_origins.contains(slot)
                                || matches!(
                                    match_pair_origin(photo, &gallery),
                                    Some((_, PhotoParity::Direct))
                                ))
                            .then_some(*slot)
                        })
                        .collect();
                    if !images.is_empty() {
                        compact_ranges.push(RegisteredAssemblyRange {
                            start: placement.first_face,
                            end: placement.end_face,
                            images,
                        });
                    }
                }
                for (slot, image, _) in &photos {
                    let Some(evidence) = locked.match_photo(image, &gallery) else {
                        continue;
                    };
                    let Some(placement) = placements.get(&evidence.owner_id) else {
                        continue;
                    };
                    if established.insert(evidence.owner_id) {
                        let mut witness = assembly_witness(
                            placement,
                            *slot,
                            evidence.point,
                            evidence.rgb,
                            evidence.overlap,
                        );
                        witness.compact_bounds = Some(evidence.bounds);
                        witnesses.push(witness);
                    }
                }
            }
        }
    }
    let bracket_reliefs = if local_relief && targets.len() == 1 {
        camera
            .zip(active_range)
            .map(|(camera, active)| {
                let assembly = BracketAssembly {
                    vertices: &model.vertices,
                    faces: &model.faces,
                    owners: &owners,
                    active,
                    anchors: &anchors,
                    camera,
                };
                [
                    find_bracket_relief(assembly.clone(), &photos, &gallery),
                    find_chin_relief(assembly, &photos, &gallery),
                ]
                .into_iter()
                .flatten()
                .collect()
            })
            .unwrap_or_default()
    } else {
        Vec::new()
    };
    let direct_image_slots = if local_relief && certify_direct_origins && camera.is_some() {
        // A direct archived exposure resolves handedness. It gives no camera angle.
        photos
            .iter()
            .filter_map(|(slot, image, _)| {
                certifies_direct_origin(image, &gallery).then_some(*slot)
            })
            .collect()
    } else {
        Vec::new()
    };
    Ok(RegisteredAssemblyProof {
        witnesses,
        viewpoints,
        compact_ranges,
        side_ranges,
        direct_image_slots,
        bracket_reliefs,
    })
}

#[tauri::command]
pub(crate) async fn register_assembly_reference(
    tab_id: u64,
    revision: u64,
    images: Vec<String>,
    camera: Option<LockedAssemblyCamera>,
    local_relief: Option<bool>,
    certify_direct_origins: Option<bool>,
    state: State<'_, AppState>,
) -> Result<RegisteredAssemblyProof, String> {
    if images.is_empty() || images.len() > 5 {
        return Err("Choose one to five reference photos.".into());
    }
    let (source, layout, placements) = {
        let ws = state.workspace.lock().map_err(|e| e.to_string())?;
        if binding(&ws, tab_id)? != revision {
            return Err("The target view changed".into());
        }
        let tab = &ws.tabs[ws.validate_active(tab_id)?];
        let Some(source) = tab.source.clone() else {
            return Ok(RegisteredAssemblyProof::default());
        };
        let Some(layout) = ws.source_layout.clone() else {
            return Ok(RegisteredAssemblyProof::default());
        };
        let placements = tab
            .mesh
            .as_ref()
            .and_then(|mesh| mesh.authored_assembly.as_ref()?.for_mesh(mesh));
        let Some(placements) = placements else {
            return Ok(RegisteredAssemblyProof::default());
        };
        (source, layout, placements.to_vec())
    };
    let result = tauri::async_runtime::spawn_blocking(move || {
        if local_relief == Some(true) {
            register_source_assembly_mode(
                source,
                layout,
                placements,
                images,
                camera,
                true,
                certify_direct_origins == Some(true),
            )
        } else {
            register_source_assembly(source, layout, placements, images, camera)
        }
    })
    .await
    .map_err(|error| error.to_string())??;
    let ws = state.workspace.lock().map_err(|e| e.to_string())?;
    if binding(&ws, tab_id)? != revision {
        return Err("The target view changed".into());
    }
    Ok(result)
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
    assign_regions(mesh, regions)?;
    slot.dirty = true;
    slot.color_histogram = None;
    ws.bump_revision();
    Ok(())
}

fn assign_regions(mesh: &mut MeshModel, regions: &[ReferenceRegion]) -> Result<(), String> {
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

#[derive(Deserialize)]
pub(crate) struct VertexEdit {
    vertex: u32,
    position: [f32; 3],
}

fn build_local_variant(
    mut mesh: MeshModel,
    moves: &[VertexEdit],
    region: &ReferenceRegion,
) -> Result<MeshModel, String> {
    use nalgebra::Vector3;
    use petgraph::graph::NodeIndex;
    use std::collections::VecDeque;

    let mut vertices = mesh.vertices.clone();
    let mut changed = vec![false; vertices.len()];
    if moves.is_empty() {
        return Err("The preview has no geometry changes".into());
    }
    for edit in moves {
        let i = edit.vertex as usize;
        let point = vertices.get_mut(i).ok_or("Unknown geometry vertex")?;
        if !edit.position.iter().all(|p| p.is_finite())
            || *point == edit.position
            || std::mem::replace(&mut changed[i], true)
        {
            return Err("Invalid geometry edit".into());
        }
        *point = edit.position;
    }

    let normal = |points: &[[f32; 3]], face: [u32; 3]| {
        let [a, b, c] = face.map(|i| Vector3::from(points[i as usize]).cast::<f64>());
        (b - a).cross(&(c - a))
    };
    let mut touched = vec![false; mesh.faces.len()];
    let mut used = vec![false; vertices.len()];
    for (face, &triangle) in mesh.faces.iter().enumerate() {
        if !triangle.iter().any(|&i| changed[i as usize]) {
            continue;
        }
        if mesh.hidden_labels.contains(&mesh.segment_labels[face]) {
            return Err("The edit touches a hidden face".into());
        }
        // Reject faces that flipped or collapsed compared with the source.
        let before = normal(&mesh.vertices, triangle);
        let after = normal(&vertices, triangle);
        if before.dot(&after) <= 1e-4 * before.norm_squared() {
            return Err("The edit folds or collapses a face".into());
        }
        touched[face] = true;
        for i in triangle {
            used[i as usize] = true;
        }
    }
    if moves.iter().any(|edit| !used[edit.vertex as usize]) {
        return Err("The edit moves a vertex outside the surface".into());
    }

    assign_regions(&mut mesh, std::slice::from_ref(region))?;
    mesh.vertices = vertices;
    mesh.source_path = None;
    mesh.source_plate_count = 1;
    mesh.compute_normals();
    mesh.compute_bbox();
    crate::mesh::loader::build_mesh_indices(&mut mesh, &|_, _| {});

    // A transition face can keep its old label. Every affected patch still needs
    // an edge path to a face in the generated region.
    let mut queue = VecDeque::new();
    for &face in &region.face_indices {
        if std::mem::take(&mut touched[face as usize]) {
            queue.push_back(NodeIndex::new(face as usize));
        }
    }
    while let Some(face) = queue.pop_front() {
        for adjacent in mesh.face_adjacency.neighbors(face) {
            if std::mem::take(&mut touched[adjacent.index()]) {
                queue.push_back(adjacent);
            }
        }
    }
    if touched.contains(&true) {
        return Err("The edit contains geometry disconnected from the selected region".into());
    }
    Ok(mesh)
}

fn append_local_variant(
    ws: &mut Workspace,
    tab_id: u64,
    revision: u64,
    mesh: MeshModel,
) -> Result<u64, String> {
    if binding(ws, tab_id)? != revision {
        return Err(
            "The source model changed. Generate a new preview before applying geometry.".into(),
        );
    }
    let old_name = &ws.tabs[ws.validate_active(tab_id)?].name;
    let name = format!(
        "{} · OpenSCAD",
        old_name.chars().take(116).collect::<String>()
    );
    ws.append(mesh, name)
}

#[tauri::command]
pub(crate) async fn apply_reference_geometry_variant(
    tab_id: u64,
    revision: u64,
    moves: Vec<VertexEdit>,
    region: ReferenceRegion,
    state: State<'_, AppState>,
) -> Result<Response, String> {
    let snapshot = {
        let ws = state.workspace.lock().map_err(|error| error.to_string())?;
        if binding(&ws, tab_id)? != revision {
            return Err(
                "The source model changed. Generate a new preview before applying geometry.".into(),
            );
        }
        let plate = &ws.tabs[ws.validate_active(tab_id)?];
        plate
            .mesh
            .as_ref()
            .ok_or("No mesh loaded")?
            .projection_snapshot()
    };
    let variant = tauri::async_runtime::spawn_blocking(move || {
        build_local_variant(snapshot, &moves, &region)
    })
    .await
    .map_err(|error| format!("Could not build the local geometry variant: {error}"))??;
    let mut ws = state.workspace.lock().map_err(|error| error.to_string())?;
    append_local_variant(&mut ws, tab_id, revision, variant)?;
    let dto = ws.dto()?;
    drop(ws);
    mesh_response(dto)
}

#[derive(Deserialize)]
pub(crate) struct CavityRearPhotoProof {
    size: [usize; 2],
    mask: String,
    point: [f64; 2],
}

fn verify_cavity_rear_photo(
    source: &std::path::Path,
    image: &str,
    proof: CavityRearPhotoProof,
) -> Result<bool, String> {
    use crate::threemf::assembly_hints::{model_gallery, GalleryResolution};
    use base64::{engine::general_purpose::STANDARD, Engine};

    let [width, height] = proof.size;
    if !(120..=720).contains(&width)
        || !(120..=720).contains(&height)
        || !proof.point.iter().all(|value| (0.0..=1.0).contains(value))
    {
        return Ok(false);
    }
    let count = width * height;
    let packed_size = count.div_ceil(8);
    if proof.mask.len() != packed_size.div_ceil(3) * 4 {
        return Ok(false);
    }
    let Ok(bits) = STANDARD.decode(proof.mask) else {
        return Ok(false);
    };
    if bits.len() != packed_size {
        return Ok(false);
    }
    super::vision::validate_image(image)?;
    let photo = super::vision::decode_primary(image)?;
    let gallery = model_gallery(source, GalleryResolution::LocalRelief)?;
    let mask: Vec<_> = (0..count).map(|i| (bits[i / 8] >> (i % 8)) & 1).collect();
    Ok(super::reference_assembly_badge::check_archive_region_at_pin(
        &photo, &gallery, proof.size, &mask, proof.point,
    ))
}

#[tauri::command]
pub(crate) async fn check_cavity_rear_reference(
    tab_id: u64,
    revision: u64,
    image: String,
    proof: CavityRearPhotoProof,
    state: State<'_, AppState>,
) -> Result<bool, String> {
    let source = {
        let ws = state.workspace.lock().map_err(|e| e.to_string())?;
        if binding(&ws, tab_id)? != revision {
            return Err("The target view changed".into());
        }
        let tab = &ws.tabs[ws.validate_active(tab_id)?];
        let (Some(source), Some(layout)) = (&tab.source, &ws.source_layout) else {
            return Ok(false);
        };
        let authored = tab.mesh.as_ref().and_then(|mesh| mesh.authored_assembly.as_ref()?.for_mesh(mesh));
        if !layout.applies_to(&source.path) || authored.is_none() {
            return Ok(false);
        }
        source.path.clone()
    };
    let matches = tauri::async_runtime::spawn_blocking(move || verify_cavity_rear_photo(&source, &image, proof))
        .await
        .map_err(|error| error.to_string())??;
    let ws = state.workspace.lock().map_err(|e| e.to_string())?;
    if binding(&ws, tab_id)? != revision {
        return Err("The target view changed".into());
    }
    Ok(matches)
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
    fn local_geometry_preview_needs_no_assembly_or_photo() {
        let (mut ws, tab) = fixture();
        let revision = binding(&ws, tab).unwrap();
        let plate = geometry_label_mesh(&ws, tab, revision, true).unwrap();
        let labels = super::super::reference_materials::geometry_labels(plate).unwrap();
        assert_eq!(labels.len(), 4);
        assert_eq!(binding(&ws, tab).unwrap(), revision);
        assert!(!ws.tabs[0].dirty);
        ws.bump_revision();
        assert!(geometry_label_mesh(&ws, tab, revision, true).is_err());
        ws.tabs[0].mesh.as_mut().unwrap().hidden_labels.insert(8);
        assert!(geometry_label_mesh(&ws, tab, ws.edit_revision, true).is_err());
    }

    #[test]
    fn reference_geometry_labels_use_print_plate_geometry_without_editing_the_workspace() {
        use crate::threemf::assembly_hints::{AssemblyHints, AuthoredPlacement};

        let (mut ws, tab) = fixture();
        let revision = binding(&ws, tab).unwrap();
        assert_eq!(
            geometry_label_mesh(&ws, tab, revision, false).err().unwrap(),
            "The plate has no usable assembly placements"
        );

        let mesh = ws.tabs[0].mesh.as_mut().unwrap();
        let vertices: Vec<_> = mesh.vertices.iter().map(|&[x, y, z]| [x + 4., y, z]).collect();
        let faces: Vec<_> = mesh
            .faces
            .iter()
            .map(|face| face.map(|index| index + 4))
            .collect();
        mesh.vertices.extend(vertices);
        mesh.faces.extend(faces);
        mesh.segment_labels.extend([8, 7, 8, 8]);
        mesh.face_colors.extend([[25, 75, 150, 255]; 4]);
        let identity = [1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.];
        let mut pose = identity;
        pose[9] = -2.;
        mesh.authored_assembly = AssemblyHints::seal(
            mesh,
            vec![
                AuthoredPlacement {
                    object_id: 1,
                    first_face: 0,
                    end_face: 4,
                    to_assembly: identity,
                    to_object_space: Some(identity),
                },
                AuthoredPlacement {
                    object_id: 2,
                    first_face: 4,
                    end_face: 8,
                    to_assembly: identity,
                    to_object_space: Some(pose),
                },
            ],
        );
        assert!(mesh.authored_assembly.is_some());
        let original_labels = mesh.segment_labels.clone();
        let original_colors = mesh.face_colors.clone();
        let original_faces = mesh.faces.clone();
        let original_vertices = mesh.vertices.clone();

        let plate = geometry_label_mesh(&ws, tab, revision, false).unwrap();
        let (photo_plate, assembly) = material_meshes(&ws, tab, revision).unwrap();
        assert_eq!(plate.faces, original_faces);
        assert_eq!(plate.vertices, original_vertices);
        assert_eq!(plate.faces, photo_plate.faces);
        assert_eq!(plate.vertices, photo_plate.vertices);
        assert_ne!(plate.vertices, assembly.vertices);
        assert!(plate.face_colors.is_empty());
        assert!(plate.segment_labels.is_empty());

        let labels = super::super::reference_materials::geometry_labels(plate).unwrap();
        assert_eq!(labels.len(), 8);
        assert!(labels[..4].iter().all(|label| !labels[4..].contains(label)));
        let mesh = ws.tabs[0].mesh.as_ref().unwrap();
        assert_eq!(mesh.face_colors, original_colors);
        assert_eq!(mesh.segment_labels, original_labels);
        assert_eq!(mesh.faces, original_faces);
        assert_eq!(mesh.vertices, original_vertices);
        assert!(!ws.tabs[0].dirty);
        assert_eq!(binding(&ws, tab).unwrap(), revision);

        ws.tabs[0].mesh.as_mut().unwrap().hidden_labels.insert(8);
        ws.bump_revision();
        assert_eq!(
            geometry_label_mesh(&ws, tab, revision, false).err().unwrap(),
            "The target view changed"
        );
        assert_eq!(
            geometry_label_mesh(&ws, tab, ws.edit_revision, false).err().unwrap(),
            "Show all faces before generating geometry labels"
        );
        let (mut other, _) = fixture();
        ws.append(other.tabs[0].mesh.take().unwrap(), "Other tab".into())
            .unwrap();
        assert!(geometry_label_mesh(&ws, tab, ws.edit_revision, false).is_err());
    }

    #[test]
    fn local_geometry_variant_preserves_source_and_rejects_inverted_faces() {
        let (mut ws, tab) = fixture();
        let revision = binding(&ws, tab).unwrap();
        let mesh = ws.tabs[0].mesh.as_ref().unwrap();
        let original_vertices = mesh.vertices.clone();
        let original_faces = mesh.faces.clone();
        let original_colors = mesh.face_colors.clone();
        let original_labels = mesh.segment_labels.clone();

        let inverted = [VertexEdit {
            vertex: 2,
            position: [0., -1., 0.],
        }];
        assert!(
            build_local_variant(mesh.projection_snapshot(), &inverted, &region("Lip", &[0]))
                .is_err()
        );
        let unrelated = [VertexEdit {
            vertex: 3,
            position: [0., 0., 1.5],
        }];
        assert!(
            build_local_variant(mesh.projection_snapshot(), &unrelated, &region("Lip", &[0]))
                .is_err()
        );

        let moves = [VertexEdit {
            vertex: 2,
            position: [0., 1.1, 0.],
        }];
        let variant =
            build_local_variant(mesh.projection_snapshot(), &moves, &region("Lip", &[0])).unwrap();
        let variant_tab = append_local_variant(&mut ws, tab, revision, variant).unwrap();

        assert_eq!(ws.active_id(), Some(variant_tab));
        let source = ws.tabs[0].mesh.as_ref().unwrap();
        assert_eq!(source.vertices, original_vertices);
        assert_eq!(source.segment_labels, original_labels);
        assert!(!ws.tabs[0].dirty);
        let edited = ws.tabs[1].mesh.as_ref().unwrap();
        assert_eq!(edited.vertices[2], [0., 1.1, 0.]);
        assert_eq!(edited.faces, original_faces);
        assert_eq!(edited.face_colors, original_colors);
        assert_eq!(edited.segment_labels[1..], original_labels[1..]);
        assert_eq!(edited.segments[&edited.segment_labels[0]].name, "Lip");
        assert_eq!(edited.normals.len(), original_faces.len());
    }

    #[test]
    #[ignore = "requires the benchmark cup and the OpenSCAD rim previews"]
    fn read_back_local_rim_variants() {
        read_back_local_variants("CYM_RIM", &["height", "thickness"], "rim", None);
    }

    #[test]
    #[ignore = "requires the Exaid project and the OpenSCAD slot previews"]
    fn read_back_local_recess_variants() {
        read_back_local_variants("CYM_RECESS", &["width", "depth"], "recess", Some(0));
    }

    #[test]
    #[ignore = "requires the motorcycle project and OpenSCAD wheel and axle previews"]
    fn read_back_local_gear_variants() {
        read_back_local_variants(
            "CYM_GEAR",
            &["front-tire", "rear-tire", "front-axle", "rear-axle"],
            "gear",
            Some(0),
        );
    }

    fn read_back_local_variants(prefix: &str, names: &[&str], file: &str, source_plate: Option<usize>) {
        use crate::export::threemf::{write_project_3mf, ProjectPlate, ProjectWritePurpose};
        use std::path::PathBuf;

        #[derive(Deserialize)]
        struct Preview {
            moves: Vec<VertexEdit>,
            region: ReferenceRegion,
        }
        let source = PathBuf::from(std::env::var_os(format!("{prefix}_SOURCE")).unwrap());
        let evidence = PathBuf::from(std::env::var_os(format!("{prefix}_EVIDENCE")).unwrap());
        let progress = |_, _: &str| {};
        for name in names {
            let wire = std::fs::read(evidence.join(format!("{name}.json"))).unwrap();
            let preview: Preview = serde_json::from_slice(&wire).unwrap();
            let mut ws = Workspace::new();
            let tab = if let Some(index) = source_plate {
                ws.open_project(&source, &progress).unwrap();
                let tab = ws.tabs[index].id;
                ws.switch(tab).unwrap();
                tab
            } else {
                let mesh = crate::mesh::loader::load_stl(&source, &progress).unwrap();
                ws.append(mesh, "圆口杯".into()).unwrap()
            };
            let source_index = ws.index(tab).unwrap();
            let revision = binding(&ws, tab).unwrap();
            let original = ws.tabs[source_index].mesh.as_ref().unwrap();
            let variant = build_local_variant(original.projection_snapshot(), &preview.moves, &preview.region).unwrap();
            let selected: std::collections::HashSet<_> =
                preview.region.face_indices.iter().map(|&face| face as usize).collect();
            let moved: std::collections::HashSet<_> =
                preview.moves.iter().map(|edit| edit.vertex as usize).collect();
            assert_eq!(original.face_colors, variant.face_colors);
            assert!(original.segment_labels.iter().zip(&variant.segment_labels).enumerate()
                .all(|(index, (a, b))| a == b || selected.contains(&index)));
            assert!(original.vertices.iter().zip(&variant.vertices).enumerate()
                .all(|(index, (a, b))| a == b || moved.contains(&index)));
            let id = append_local_variant(&mut ws, tab, revision, variant).unwrap();
            assert_eq!(ws.active_id(), Some(id));
            let variant_index = ws.index(id).unwrap();
            for index in 0..ws.tabs.len() {
                ws.ensure_resident(index).unwrap();
            }
            let path = evidence.join(format!("{file}-{name}.3mf"));
            let plates: Vec<_> = ws.tabs.iter().map(|plate| ProjectPlate {
                name: plate.name.clone(),
                mesh: plate.mesh.as_ref().unwrap(),
            }).collect();
            write_project_3mf(
                &plates, variant_index, &path, None, None, ProjectWritePurpose::EngineeringSave, &progress
            ).unwrap();
            for (index, plate) in plates.iter().enumerate() {
                let loaded = crate::threemf::load_plate(&path, index, &progress).unwrap().mesh;
                let expected = plate.mesh;
                assert_eq!(loaded.faces, expected.faces);
                assert_eq!(loaded.segment_labels, expected.segment_labels);
                assert_eq!(loaded.face_colors, expected.face_colors);
                assert_eq!(loaded.segment_names, expected.segment_names);
                assert_eq!(loaded.vertices.len(), expected.vertices.len());
                let error = loaded.vertices.iter().zip(&expected.vertices)
                    .flat_map(|(v, e)| v.iter().zip(e).map(|(x, y)| (x - y).abs()))
                    .fold(0.0_f32, f32::max);
                assert!(error < 0.0001, "3MF position error: {error} mm");
                if index == variant_index {
                    let label = loaded.segment_labels[preview.region.face_indices[0] as usize];
                    assert_eq!(loaded.segments[&label].name, preview.region.name);
                    assert_eq!(loaded.segments[&label].face_count as usize, preview.region.face_indices.len());
                }
            }
            println!("{name}: {} vertices moved, {} faces relabelled, {} plates saved and reopened",
                preview.moves.len(), preview.region.face_indices.len(), plates.len());
        }
    }

    #[test]
    #[ignore = "replay OpenSCAD piece previews from a local batch manifest"]
    fn verify_piece_variants() {
        use crate::export::threemf::{write_project_3mf, ProjectPlate, ProjectWritePurpose};
        use std::{fs, path::PathBuf};
        #[derive(Deserialize)]
        struct Batch {
            input: PathBuf,
            plate: usize,
            previews: Vec<PathBuf>,
        }
        #[derive(Deserialize)]
        struct Preview {
            moves: Vec<VertexEdit>,
            region: ReferenceRegion,
        }
        let path = std::env::var_os("CYM_PIECE_VARIANTS").unwrap();
        let batches: Vec<Batch> = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
        let progress = |_, _: &str| {};
        let mut failures = 0;
        for batch in batches {
            let original = crate::threemf::load_plate(&batch.input, batch.plate, &progress)
                .unwrap()
                .mesh;
            for path in batch.previews {
                let preview: Preview = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
                let mut selected = vec![false; original.faces.len()];
                for &f in &preview.region.face_indices {
                    selected[f as usize] = true;
                }
                let variant = match build_local_variant(
                    original.projection_snapshot(),
                    &preview.moves,
                    &preview.region,
                ) {
                    Ok(mesh) => mesh,
                    Err(e) => {
                        eprintln!("Rejected {}: {e}", path.display());
                        failures += 1;
                        continue;
                    }
                };
                assert_eq!(variant.face_colors, original.face_colors);
                for (i, tri) in original.faces.iter().enumerate() {
                    if !selected[i] {
                        assert_eq!(variant.segment_labels[i], original.segment_labels[i]);
                        for &v in tri {
                            assert_eq!(variant.vertices[v as usize], original.vertices[v as usize]);
                        }
                    }
                }
                let output = path.with_extension("3mf");
                write_project_3mf(
                    &[ProjectPlate {
                        name: preview.region.name.clone(),
                        mesh: &variant,
                    }],
                    0,
                    &output,
                    None,
                    None,
                    ProjectWritePurpose::EngineeringSave,
                    &progress,
                )
                .unwrap();
                let loaded = crate::threemf::load_plate(&output, 0, &progress)
                    .unwrap()
                    .mesh;
                assert_eq!(loaded.faces.len(), variant.faces.len());
                assert!(
                    loaded.faces == variant.faces
                        && loaded.segment_labels == variant.segment_labels
                );
                assert_eq!(loaded.vertices.len(), variant.vertices.len());
                assert!(loaded
                    .vertices
                    .iter()
                    .flatten()
                    .zip(variant.vertices.iter().flatten())
                    .all(|(x, y)| (x - y).abs() < 0.0001));
                println!("Verified {}", path.display());
            }
        }
        assert_eq!(failures, 0);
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

#[cfg(test)]
mod source_registration_tests {
    use super::*;
    use base64::Engine;

    #[test]
    #[ignore = "set CYM_REFERENCE_SOURCE and CYM_REFERENCE_GEOMETRY_OUTPUT for a real 3MF"]
    fn record_reference_geometry_labels() {
        use std::{env, fs::File, io::BufWriter, path::PathBuf};

        let path = PathBuf::from(env::var_os("CYM_REFERENCE_SOURCE").unwrap());
        let output = PathBuf::from(env::var_os("CYM_REFERENCE_GEOMETRY_OUTPUT").unwrap());
        let mut ws = Workspace::new();
        ws.open_project(&path, &|_, _| {}).unwrap();
        if let Ok(index) = env::var("CYM_REFERENCE_PLATE") {
            let index = index.parse::<usize>().unwrap();
            ws.switch(ws.tabs[index].id).unwrap();
        }
        let id = ws.active_id().unwrap();
        let revision = binding(&ws, id).unwrap();
        let plate = geometry_label_mesh(&ws, id, revision, false).unwrap();
        let face_count = plate.faces.len();
        let labels = super::super::reference_materials::geometry_labels(plate).unwrap();
        assert_eq!(labels.len(), face_count);
        assert_eq!(binding(&ws, id).unwrap(), revision);
        serde_json::to_writer(BufWriter::new(File::create(output).unwrap()), &labels).unwrap();
    }

    #[test]
    #[ignore = "evaluates a real 3MF with an alpha reference"]
    fn record_reference_materials() {
        let path = std::path::PathBuf::from(std::env::var_os("CYM_REFERENCE_SOURCE").unwrap());
        let photo = image::open(std::env::var_os("CYM_REFERENCE_MATERIAL_IMAGE").unwrap())
            .unwrap()
            .to_rgba8();
        let mut ws = Workspace::new();
        ws.open_project(&path, &|_, _| {}).unwrap();
        let id = ws.active_id().unwrap();
        let (plate, assembly) = material_meshes(&ws, id, binding(&ws, id).unwrap()).unwrap();
        let patches =
            crate::commands::reference_materials::suggestions(plate, assembly, &photo).unwrap();
        serde_json::to_writer(
            std::fs::File::create(std::env::var_os("CYM_REFERENCE_MATERIAL_OUTPUT").unwrap()).unwrap(),
            &patches,
        )
        .unwrap();
    }

    #[test]
    #[ignore = "records the real reference-dialog fixtures for benchmark capture"]
    fn record_reference_fixture() {
        use std::{io::BufWriter, path::PathBuf};

        let path = PathBuf::from(std::env::var_os("CYM_REFERENCE_SOURCE").unwrap());
        let target = PathBuf::from(std::env::var_os("CYM_REFERENCE_FIXTURE").unwrap());
        let progress = |_, _: &str| {};
        let mut ws = Workspace::new();
        if path.extension().is_some_and(|s| s.eq_ignore_ascii_case("stl")) {
            let mesh = crate::mesh::loader::load_stl(&path, &progress).unwrap();
            ws.append(mesh, "Reference test".into()).unwrap();
        } else {
            ws.open_project(&path, &progress).unwrap();
            let source_plate = std::env::var("CYM_REFERENCE_PLATE").map_or(0, |v| v.parse().unwrap());
            ws.switch(ws.tabs[source_plate].id).unwrap();
        }
        let id = ws.active_id().unwrap();
        let revision = binding(&ws, id).unwrap();
        let mesh = ws.tabs[ws.validate_active(id).unwrap()].mesh.as_ref().unwrap();
        let placements = mesh.authored_assembly.as_ref().and_then(|hints| hints.for_mesh(mesh));
        let project = ws.dto().unwrap();
        let assembly = placements.map(|_| snapshot_assembly(&ws, id, revision, false).unwrap().finish(id).unwrap());
        let original_objects = placements.filter(|items| items.len() > 1 && items.iter().all(|item| item.to_object_space.is_some()))
            .map(|_| snapshot_assembly(&ws, id, revision, true).unwrap().finish(id).unwrap());
        let writer = BufWriter::new(std::fs::File::create(target).unwrap());
        serde_json::to_writer(writer, &serde_json::json!({
            "plate": project,
            "assembly": assembly,
            "originalObjects": original_objects,
            "authoredAssembly": placements,
        })).unwrap();
    }

    #[test]
    #[ignore = "requires the original six-plate Exaid 3MF and its rear photo"]
    fn source_assembly_witnesses_bind_original_whole_faces() {
        let source_path =
            std::path::PathBuf::from(std::env::var("CYM_REGISTRATION_REAL_3MF").unwrap());
        let wire = std::env::var_os("CYM_REGISTRATION_WIRE").map(|path| {
            serde_json::from_slice::<serde_json::Value>(&std::fs::read(path).unwrap()).unwrap()
        });
        if let Some(request) = wire.as_ref().filter(|value| value["mode"] == "cavity-rear") {
            let proof = serde_json::from_value(request["proof"].clone()).unwrap();
            let photo = request["image"].as_str().unwrap();
            eprintln!("Exaid assembly witnesses {}", verify_cavity_rear_photo(&source_path, photo, proof).unwrap());
            return;
        }
        let progress = &|_, _: &str| {};
        let (index, _, layout) = crate::threemf::open_active_plate(&source_path, progress).unwrap();
        let layout = layout.unwrap();
        let source = SourcePlate {
            path: source_path,
            count: index.plates.len() as u32,
            index: wire
                .as_ref()
                .and_then(|v| v["plateIndex"].as_u64())
                .unwrap_or(4) as usize,
        };
        let plate = layout.load(&source.path, source.index, progress).unwrap();
        let placements = plate
            .mesh
            .authored_assembly
            .as_ref()
            .unwrap()
            .for_mesh(&plate.mesh)
            .unwrap()
            .to_vec();
        if let Some(wire) = wire {
            let images: Vec<String> = serde_json::from_value(wire["images"].clone()).unwrap();
            if wire["mode"].as_str() == Some("parity") {
                let states = source_photo_parity(&source.path, &images).unwrap();
                eprintln!(
                    "Exaid assembly witnesses {}",
                    serde_json::to_string(&states).unwrap()
                );
                return;
            }
            let camera = wire
                .get("camera")
                .and_then(|value| serde_json::from_value(value.clone()).ok());
            let local_relief = wire["localRelief"].as_bool() == Some(true);
            let certify_direct_origins = wire["certifyDirectOrigins"].as_bool() == Some(true);
            let witnesses = register_source_assembly_mode(
                source,
                layout,
                placements,
                images,
                camera,
                local_relief,
                certify_direct_origins,
            )
            .unwrap();
            eprintln!(
                "Exaid assembly witnesses {}",
                serde_json::to_string(&witnesses).unwrap()
            );
            return;
        }
        let photo_path =
            std::path::PathBuf::from(std::env::var("CYM_REGISTRATION_REAR_PHOTO").unwrap());
        let photo = image::ImageReader::open(photo_path)
            .unwrap()
            .with_guessed_format()
            .unwrap()
            .decode()
            .unwrap()
            .into_rgb8();
        let data = |photo: image::RgbImage| {
            let mut bytes = std::io::Cursor::new(Vec::new());
            photo
                .write_to(&mut bytes, image::ImageFormat::Jpeg)
                .unwrap();
            format!(
                "data:image/jpeg;base64,{}",
                base64::engine::general_purpose::STANDARD.encode(bytes.into_inner())
            )
        };
        let witnesses = register_source_assembly(
            source,
            layout,
            placements.clone(),
            vec![
                data(photo.clone()),
                data(image::imageops::flip_horizontal(&photo)),
            ],
            None,
        )
        .unwrap();
        let mut observed: Vec<_> = witnesses
            .witnesses
            .iter()
            .map(|w| {
                assert_eq!(w.image, 1);
                assert!(w.point.iter().all(|x| (0.0..=1.0).contains(x)));
                let owner = placements
                    .iter()
                    .find(|p| p.first_face == w.start && p.end_face == w.end)
                    .unwrap();
                (owner.object_id, w.end - w.start)
            })
            .collect();
        observed.sort_unstable();
        assert_eq!(observed, [(4, 2940), (10, 2718)]);
        eprintln!(
            "Exaid assembly witnesses {}",
            serde_json::to_string(&witnesses).unwrap()
        );
    }
}
