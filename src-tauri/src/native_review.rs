use std::fmt;
use std::fs::File;
use std::io::{BufWriter, Write};
use std::path::Path;

use serde::de::{self, SeqAccess, Visitor};
use serde::{Deserialize, Deserializer, Serialize};

use crate::export::threemf::{write_project_3mf, ProjectPlate, ProjectWritePurpose};
use crate::mesh::exchange::validate_geometry;
#[cfg(feature = "native-cli")]
use crate::mesh::model::Segment;
use crate::mesh::model::{MeshModel, MAX_SEGMENT_NAME_CHARS};
use crate::threemf::paint_groups::{GroupLayer, PaintGroup, PaintGroups};
use crate::threemf::{
    load_plate, EngineeringState, ImportedPlate, WhiteTopologyTrace, MAX_EDITOR_FACES,
};

#[derive(Deserialize)]
pub(crate) struct ReviewGeometry {
    #[serde(deserialize_with = "bounded_sequence::<_, _, { MAX_EDITOR_FACES * 3 }>")]
    pub vertices: Vec<[f32; 3]>,
    #[serde(deserialize_with = "bounded_sequence::<_, _, MAX_EDITOR_FACES>")]
    pub faces: Vec<[u32; 3]>,
}

#[derive(Deserialize)]
pub(crate) struct ReviewLabels(
    #[serde(deserialize_with = "bounded_sequence::<_, _, MAX_EDITOR_FACES>")] pub Vec<u32>,
);

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct ReviewMetadata {
    #[serde(deserialize_with = "bounded_sequence::<_, _, MAX_EDITOR_FACES>")]
    pub names: Vec<String>,
    #[serde(default)]
    pub paint_groups: Vec<PaintGroup>,
    #[serde(default)]
    pub paint_families: Vec<PaintGroup>,
}

fn bounded_sequence<'de, D, T, const LIMIT: usize>(input: D) -> Result<Vec<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    struct Bounded<T, const LIMIT: usize>(std::marker::PhantomData<T>);

    impl<'de, T: Deserialize<'de>, const LIMIT: usize> Visitor<'de> for Bounded<T, LIMIT> {
        type Value = Vec<T>;

        fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
            write!(formatter, "an array of at most {LIMIT} entries")
        }

        fn visit_seq<S: SeqAccess<'de>>(self, mut seq: S) -> Result<Self::Value, S::Error> {
            let mut entries = Vec::new();
            while let Some(entry) = seq.next_element()? {
                if entries.len() == LIMIT {
                    return Err(de::Error::custom(format!("Array exceeds {LIMIT} entries")));
                }
                entries.push(entry);
            }
            Ok(entries)
        }
    }

    input.deserialize_seq(Bounded::<T, LIMIT>(std::marker::PhantomData))
}

pub(crate) fn check_editor_budget(vertices: usize, faces: usize) -> Result<(), String> {
    if faces > MAX_EDITOR_FACES || vertices > MAX_EDITOR_FACES * 3 {
        return Err(format!(
            "CYM editor plate budget exceeded ({vertices} vertices, {faces} faces; limits {} vertices, {MAX_EDITOR_FACES} faces)",
            MAX_EDITOR_FACES * 3,
        ));
    }
    Ok(())
}

pub(crate) fn build_review_mesh(
    geometry: ReviewGeometry,
    labels: Vec<u32>,
    metadata: ReviewMetadata,
) -> Result<MeshModel, String> {
    check_editor_budget(geometry.vertices.len(), geometry.faces.len())?;
    validate_geometry(&geometry.vertices, &geometry.faces)?;
    if labels.len() != geometry.faces.len() {
        return Err("Expected one label per face".into());
    }
    if metadata.names.len() > labels.len() {
        return Err("There are more named regions than faces".into());
    }
    let mut named_regions = vec![false; metadata.names.len()];
    for &label in &labels {
        if label > 0 {
            if let Some(present) = named_regions.get_mut(label as usize - 1) {
                *present = true;
            }
        }
    }
    let mut mesh = MeshModel::new();
    for (index, (name, present)) in metadata.names.into_iter().zip(named_regions).enumerate() {
        if !present {
            return Err(format!("Named region {} has no faces", index + 1));
        }
        if name.is_empty()
            || name.trim() != name
            || name.chars().count() > MAX_SEGMENT_NAME_CHARS
            || name.chars().any(char::is_control)
        {
            return Err(format!("Invalid name for region {}", index + 1));
        }
        mesh.segment_names.insert((index + 1) as u32, name);
    }
    mesh.vertices = geometry.vertices;
    mesh.faces = geometry.faces;
    mesh.segment_labels = labels;
    if !metadata.paint_groups.is_empty() {
        mesh.paint_groups = Some(PaintGroups::seal(&mesh, metadata.paint_groups)?);
    }
    if !metadata.paint_families.is_empty() {
        mesh.paint_families = Some(PaintGroups::seal(&mesh, metadata.paint_families)?);
    }
    mesh.init_default_colors();
    mesh.compute_bbox();
    mesh.rebuild_segments();
    Ok(mesh)
}

#[cfg(all(test, feature = "desktop"))]
pub(crate) fn verify_geometry(expected: &ReviewGeometry, actual: &MeshModel) -> Result<(), String> {
    compare_geometry(&expected.vertices, &expected.faces, actual)
}

fn compare_geometry(
    vertices: &[[f32; 3]],
    faces: &[[u32; 3]],
    actual: &MeshModel,
) -> Result<(), String> {
    if actual.faces != faces {
        return Err("3MF readback changed the original face order or indices".into());
    }
    if actual.vertices.len() != vertices.len()
        || actual
            .vertices
            .iter()
            .zip(vertices)
            .any(|(left, right)| !left.iter().zip(right).all(|(a, b)| (a - b).abs() < 0.0001))
    {
        return Err("3MF readback changed the vertex positions".into());
    }
    Ok(())
}

pub(crate) fn read_review(path: &Path, plate: usize) -> Result<ImportedPlate, String> {
    let opened = load_plate(path, plate, &|_, _| {})?;
    if opened.engineering_state != EngineeringState::Restored {
        return Err("3MF does not contain matching CYM engineering state for this plate".into());
    }
    Ok(opened)
}

pub(crate) fn write_checked_review(mesh: &MeshModel, path: &Path) -> Result<ImportedPlate, String> {
    write_project_3mf(
        &[ProjectPlate {
            name: "分区复核".into(),
            mesh,
        }],
        0,
        path,
        None,
        None,
        ProjectWritePurpose::EngineeringSave,
        &|_, _| {},
    )?;
    let opened = read_review(path, 0)?;
    let saved = &opened.mesh;
    compare_geometry(&mesh.vertices, &mesh.faces, saved)?;
    if saved.segment_labels != mesh.segment_labels || saved.segment_names != mesh.segment_names {
        return Err("3MF readback changed the face labels or region names".into());
    }
    if saved.face_colors != mesh.face_colors {
        return Err("3MF readback changed the face colors".into());
    }
    for layer in GroupLayer::ALL {
        if paint_groups(saved, layer) != paint_groups(mesh, layer) {
            return Err("3MF readback changed a paint group layer".into());
        }
    }
    Ok(opened)
}

pub(crate) fn paint_groups(mesh: &MeshModel, layer: GroupLayer) -> &[PaintGroup] {
    mesh.active_group_layer(layer)
        .map(PaintGroups::groups)
        .unwrap_or_default()
}

#[cfg(feature = "native-cli")]
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ReviewReadback<'a> {
    format_version: u8,
    engineering_state: &'static str,
    vertex_count: usize,
    face_count: usize,
    segments: Vec<Segment>,
    paint_groups: &'a [PaintGroup],
    paint_families: &'a [PaintGroup],
}

#[cfg(feature = "native-cli")]
pub(crate) fn review_readback(plate: &ImportedPlate) -> ReviewReadback<'_> {
    let mesh = &plate.mesh;
    ReviewReadback {
        format_version: 1,
        engineering_state: plate.engineering_state.as_str(),
        vertex_count: mesh.vertices.len(),
        face_count: mesh.faces.len(),
        segments: mesh.sorted_segments(),
        paint_groups: paint_groups(mesh, GroupLayer::Assembly),
        paint_families: paint_groups(mesh, GroupLayer::Family),
    }
}

pub(crate) fn write_json(path: &Path, value: &impl Serialize) -> Result<(), String> {
    let mut output = BufWriter::new(File::create(path).map_err(|e| e.to_string())?);
    serde_json::to_writer(&mut output, value).map_err(|e| e.to_string())?;
    output.flush().map_err(|e| e.to_string())
}

fn write_words(path: &Path, words: impl Iterator<Item = [u8; 4]>) -> Result<(), String> {
    let mut output = BufWriter::new(File::create(path).map_err(|e| e.to_string())?);
    for word in words {
        output.write_all(&word).map_err(|e| e.to_string())?;
    }
    output.flush().map_err(|e| e.to_string())
}

fn write_geometry(dir: &Path, vertices: &[[f32; 3]], faces: &[[u32; 3]]) -> Result<(), String> {
    write_words(
        &dir.join("v"),
        vertices.iter().flatten().map(|v| v.to_le_bytes()),
    )?;
    write_words(
        &dir.join("f"),
        faces.iter().flatten().map(|v| v.to_le_bytes()),
    )
}

pub(crate) fn write_mesh_buffers(
    dir: &Path,
    vertices: &[[f32; 3]],
    faces: &[[u32; 3]],
    labels: impl Iterator<Item = u32>,
) -> Result<(), String> {
    write_geometry(dir, vertices, faces)?;
    write_label_buffer(dir, labels)
}

pub(crate) fn write_label_buffer(
    dir: &Path,
    labels: impl Iterator<Item = u32>,
) -> Result<(), String> {
    write_words(&dir.join("labels"), labels.map(u32::to_le_bytes))
}

pub(crate) fn write_trace(
    dir: &Path,
    mesh: &MeshModel,
    trace: &WhiteTopologyTrace,
) -> Result<(), String> {
    if mesh.vertices.len() != trace.world_vertices.len() || mesh.faces.len() != trace.parents.len()
    {
        return Err("Incomplete native face correspondence".into());
    }
    write_geometry(dir, &mesh.vertices, &mesh.faces)?;
    write_words(
        &dir.join("parents"),
        trace.parents.iter().map(|v| v.to_le_bytes()),
    )?;
    let exact_translation =
        mesh.vertices
            .iter()
            .zip(&trace.world_vertices)
            .all(|(local, world)| {
                (0..3).all(|axis| {
                    ((f64::from(local[axis]) + trace.world_offset[axis]) as f32).to_bits()
                        == world[axis].to_bits()
                })
            });
    let mut info = serde_json::json!({ "formatVersion": 1, "worldOffset": trace.world_offset });
    if !exact_translation {
        write_words(
            &dir.join("worldVertices"),
            trace
                .world_vertices
                .iter()
                .flatten()
                .map(|v| v.to_le_bytes()),
        )?;
        info["worldVertices"] = "worldVertices".into();
    }
    write_json(&dir.join("info.json"), &info)
}
