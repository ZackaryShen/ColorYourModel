//! Optional source assembly poses used only by reference tools.
use serde::{Deserialize, Serialize};

use crate::export::project_state::Fingerprint;
use crate::mesh::model::MeshModel;

pub(crate) const MAX_HINTS: usize = 256;
pub(super) const MAX_SIDECAR_BYTES: u64 = 64 * 1024;

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct AuthoredPlacement {
    pub object_id: u32,
    pub first_face: u32,
    pub end_face: u32,
    /// Maps this face range from plate-local editable coordinates into author space.
    pub to_assembly: [f32; 12],
    /// Separate pose hypothesis when the supplied assembly repeats the print layout.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub to_object_space: Option<[f32; 12]>,
}

pub(crate) struct AssemblyHints {
    geometry: u64,
    placements: Vec<AuthoredPlacement>,
}

fn geometry_stamp(mesh: &MeshModel) -> u64 {
    use std::hash::{Hash, Hasher};
    // In-memory guard only. The on-disk binding uses the project fingerprint.
    let mut hash = std::collections::hash_map::DefaultHasher::new();
    mesh.faces.hash(&mut hash);
    mesh.vertices.len().hash(&mut hash);
    for point in &mesh.vertices {
        point.map(f32::to_bits).hash(&mut hash);
    }
    hash.finish()
}

fn validate(items: &[AuthoredPlacement], total: usize) -> bool {
    if !(1..=MAX_HINTS).contains(&items.len()) {
        return false;
    }
    let mut end = 0_u32;
    let mut object_ids = std::collections::HashSet::new();
    for item in items {
        if item.object_id == 0
            || !object_ids.insert(item.object_id)
            || item.first_face != end
            || item.end_face <= end
            || !item
                .to_assembly
                .iter()
                .all(|v| v.is_finite() && v.abs() <= 1e9)
            || super::model::Transform(item.to_assembly)
                .inverse()
                .is_none()
            || item.to_object_space.is_some_and(|values| {
                values.iter().any(|v| !v.is_finite() || v.abs() > 1e9)
                    || super::model::Transform(values).inverse().is_none()
            })
        {
            return false;
        }
        end = item.end_face;
    }
    end as usize == total
}

impl AssemblyHints {
    pub(crate) fn seal(mesh: &MeshModel, placements: Vec<AuthoredPlacement>) -> Option<Self> {
        if !validate(&placements, mesh.faces.len()) {
            return None;
        }
        Some(Self {
            geometry: geometry_stamp(mesh),
            placements,
        })
    }

    pub(crate) fn for_mesh<'a>(&'a self, mesh: &MeshModel) -> Option<&'a [AuthoredPlacement]> {
        (geometry_stamp(mesh) == self.geometry).then_some(&self.placements)
    }
}

pub(crate) fn part_name(ordinal: usize) -> String {
    format!("Metadata/cym/assembly_hints_{}.json", ordinal + 1)
}

#[derive(Serialize)]
struct SidecarWrite<'a> {
    version: u32,
    fingerprint: Fingerprint,
    placements: &'a [AuthoredPlacement],
}

#[derive(Deserialize)]
struct SidecarRead {
    version: u32,
    fingerprint: Fingerprint,
    placements: Vec<AuthoredPlacement>,
}

pub(crate) fn engineering_entry(
    ordinal: usize,
    mesh: &MeshModel,
    fingerprint: Fingerprint,
) -> Option<(String, Vec<u8>)> {
    let placements = mesh.authored_assembly.as_ref()?.for_mesh(mesh)?;
    let bytes = serde_json::to_vec(&SidecarWrite {
        version: 1,
        fingerprint,
        placements,
    })
    .ok()?;
    (bytes.len() as u64 <= MAX_SIDECAR_BYTES).then(|| (part_name(ordinal), bytes))
}

pub(super) fn read_engineering(
    mesh: &MeshModel,
    bytes: &[u8],
    fingerprint: Fingerprint,
) -> Option<AssemblyHints> {
    let sidecar: SidecarRead = serde_json::from_slice(bytes).ok()?;
    (sidecar.version == 1 && sidecar.fingerprint == fingerprint)
        .then(|| AssemblyHints::seal(mesh, sidecar.placements))
        .flatten()
}

/// Append in original face order. The active plate must come first so its
/// preview face indices are directly usable for the existing commit command.
pub(crate) fn append_plate(
    preview: &mut MeshModel,
    plate: &MeshModel,
    active: bool,
) -> Result<(), String> {
    append_in_space(preview, plate, active, false)
}

pub(crate) fn object_space_preview(plate: &MeshModel) -> Result<MeshModel, String> {
    let mut preview = MeshModel::new();
    append_in_space(&mut preview, plate, true, true)?;
    Ok(preview)
}

pub(crate) fn assembly_placements(
    plate: &MeshModel,
    original_objects: bool,
) -> Result<&[AuthoredPlacement], String> {
    let placements = plate
        .authored_assembly
        .as_ref()
        .and_then(|binding| binding.for_mesh(plate))
        .ok_or("The plate has no usable assembly placements")?;
    if original_objects {
        if placements.len() < 2 {
            return Err("Object-space preview needs multiple source objects".into());
        }
        if placements.iter().any(|placement| placement.to_object_space.is_none()) {
            return Err("Missing source object placement".into());
        }
    }
    Ok(placements)
}

fn append_in_space(
    preview: &mut MeshModel,
    plate: &MeshModel,
    active: bool,
    original_objects: bool,
) -> Result<(), String> {
    use crate::mesh::model::DEFAULT_FACE_COLOR;
    use std::collections::HashMap;

    let placements = assembly_placements(plate, original_objects)?;
    let total = preview
        .faces
        .len()
        .checked_add(plate.faces.len())
        .filter(|count| *count <= super::MAX_EDITOR_FACES)
        .ok_or("The assembly exceeds the editor face limit")?;
    preview.faces.reserve(total - preview.faces.len());
    for placement in placements {
        let transform = super::model::Transform(if original_objects {
            placement.to_object_space.ok_or("Missing source object placement")?
        } else {
            placement.to_assembly
        });
        let mut remapped = HashMap::new();
        for face_index in placement.first_face as usize..placement.end_face as usize {
            let mut face = plate.faces[face_index];
            for index in &mut face {
                if let Some(&id) = remapped.get(index) {
                    *index = id;
                    continue;
                }
                let vertex = plate
                    .vertices
                    .get(*index as usize)
                    .ok_or("Invalid assembly vertex")?;
                let placed = transform.apply(*vertex);
                if !placed.iter().all(|coordinate| coordinate.is_finite()) {
                    return Err("Invalid assembly coordinates".into());
                }
                let id = u32::try_from(preview.vertices.len())
                    .map_err(|_| "The assembly has too many vertices")?;
                preview.vertices.push(placed);
                remapped.insert(*index, id);
                *index = id;
            }
            preview.faces.push(face);
            preview.face_colors.push(DEFAULT_FACE_COLOR);
            preview.segment_labels.push(if active {
                plate.segment_labels[face_index]
            } else {
                0
            });
        }
    }
    Ok(())
}

#[derive(Clone, Copy)]
pub(crate) enum GalleryResolution {
    Preview,
    LocalRelief,
}

/// Bounded copies of the author's gallery for local image comparison.
pub(crate) fn model_gallery(
    path: &std::path::Path,
    resolution: GalleryResolution,
) -> Result<Vec<image::RgbImage>, String> {
    use image::ImageDecoder;
    use std::io::Cursor;

    const LOCAL_RELIEF_SIDE: u32 = 650;
    let mut package = super::opc::Package::open(path)?;
    let mut entries: Vec<_> = package
        .part_names()
        .into_iter()
        .filter(|name| {
            name.starts_with("Auxiliaries/Model Pictures/")
                && [".webp", ".jpg", ".jpeg", ".png"]
                    .iter()
                    .any(|suffix| name.to_lowercase().ends_with(suffix))
        })
        .collect();
    entries.sort_unstable();
    if entries.len() > 24 {
        return Ok(Vec::new());
    }
    let mut gallery = Vec::new();
    for entry in entries {
        let Ok(bytes) = package.read_at_most(&entry, 12 * 1024 * 1024) else {
            continue;
        };
        let Ok(reader) = image::ImageReader::new(Cursor::new(bytes)).with_guessed_format() else {
            continue;
        };
        let Ok(mut decoder) = reader.into_decoder() else {
            continue;
        };
        let (width, height) = decoder.dimensions();
        if u64::from(width) * u64::from(height) > 16_000_000 {
            continue;
        }
        let Ok(orientation) = decoder.orientation() else {
            continue;
        };
        let Ok(mut decoded) = image::DynamicImage::from_decoder(decoder) else {
            continue;
        };
        decoded.apply_orientation(orientation);
        let photo = match resolution {
            GalleryResolution::Preview => decoded.thumbnail(480, 480),
            // Match the local evidence raster and avoid a second resize of its edges.
            GalleryResolution::LocalRelief if width.max(height) > LOCAL_RELIEF_SIDE => decoded
                .resize(
                    LOCAL_RELIEF_SIDE,
                    LOCAL_RELIEF_SIDE,
                    image::imageops::FilterType::Lanczos3,
                ),
            GalleryResolution::LocalRelief => decoded,
        };
        gallery.push(photo.into_rgb8());
    }
    Ok(gallery)
}

#[cfg(test)]
mod reference_view_tests {
    use super::*;

    #[test]
    fn local_relief_gallery_preserves_more_detail_without_enlarging_small_images() {
        use crate::threemf::test_support::Fixture;
        use image::{ImageFormat, RgbImage};
        use std::io::Cursor;

        let png = |width, height| {
            let mut bytes = Cursor::new(Vec::new());
            RgbImage::new(width, height)
                .write_to(&mut bytes, ImageFormat::Png)
                .unwrap();
            bytes.into_inner()
        };
        let package = Fixture::new(&[
            ("Auxiliaries/Model Pictures/a.png", png(560, 280)),
            ("Auxiliaries/Model Pictures/b.png", png(1000, 500)),
        ]);
        let preview = model_gallery(package.path(), GalleryResolution::Preview).unwrap();
        let relief = model_gallery(package.path(), GalleryResolution::LocalRelief).unwrap();
        assert_eq!(
            preview.iter().map(RgbImage::dimensions).collect::<Vec<_>>(),
            [(480, 240); 2]
        );
        assert_eq!(
            relief.iter().map(RgbImage::dimensions).collect::<Vec<_>>(),
            [(560, 280), (650, 325)]
        );
    }

    #[test]
    fn assembly_preview_keeps_edited_face_ordinals_before_context_faces() {
        let mut plate = MeshModel::new();
        plate.vertices = vec![[10., 0., 0.], [11., 0., 0.], [10., 1., 0.]];
        plate.faces = vec![[0, 1, 2]];
        plate.segment_labels = vec![77];
        plate.authored_assembly = AssemblyHints::seal(
            &plate,
            vec![AuthoredPlacement {
                object_id: 7,
                first_face: 0,
                end_face: 1,
                to_assembly: [0., 1., 0., -1., 0., 0., 0., 0., 1., -5., -10., 2.],
                to_object_space: None,
            }],
        );
        let mut preview = MeshModel::new();
        append_plate(&mut preview, &plate, true).unwrap();
        append_plate(&mut preview, &plate, false).unwrap();
        assert_eq!(preview.vertices[0], [-5., 0., 2.]);
        assert_eq!(preview.vertices[1], [-5., 1., 2.]);
        assert_eq!(preview.faces, vec![[0, 1, 2], [3, 4, 5]]);
        assert_eq!(preview.segment_labels, vec![77, 0]);
    }
}
