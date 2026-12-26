//! Exercise the handoff between projection ownership and the slicer's slot table.
use super::paint_color::encode_snapmaker_paint_color;
use super::source_presets::SourcePresets;
use super::texture_mapping::{
    preview, TextureColorAssignment, TextureExportSnapshot, TextureSlotMapping,
};
use super::threemf::{
    write_mapped_texture_3mf, write_project_3mf, ProjectPlate, ProjectWritePurpose,
};
use crate::mesh::model::MeshModel;
use crate::paint::gradient::GradientSample;
use crate::threemf::opc::Package;
use std::path::Path;

fn profile_archive(path: &Path, native_recipes: usize) -> SourcePresets {
    use std::io::Write;
    let mut archive = zip::ZipWriter::new(std::fs::File::create(path).unwrap());
    archive
        .start_file(
            "Metadata/project_settings.config",
            zip::write::SimpleFileOptions::default(),
        )
        .unwrap();
    let mut profile = serde_json::json!({
        "printer_model": "Snapmaker U1", "nozzle_diameter": vec!["0.4"; 4],
        "filament_colour": ["#FF0000", "#0000FF", "#AABBCC", "#AABBCC"],
        "filament_settings_id": ["custom red", "custom blue", "custom grey", "other grey"],
    });
    if native_recipes > 0 {
        profile["mixed_filament_definitions"] = (1..=native_recipes)
            .map(|id| format!("1,2,1,1,50,0,g,w,m0,z0,xa0,xb0,d0,o0,u{id},cm0"))
            .collect::<Vec<_>>()
            .join(";")
            .into();
    }
    archive
        .write_all(&serde_json::to_vec(&profile).unwrap())
        .unwrap();
    archive.finish().unwrap();
    SourcePresets::read(path).unwrap().unwrap()
}

fn confirmed(mesh: &MeshModel, slot: u8) -> (String, TextureSlotMapping) {
    let view = preview(mesh).unwrap();
    let profile = view.source_profile.unwrap();
    let assignments = view
        .rows
        .into_iter()
        .map(|row| TextureColorAssignment { rgb: row.rgb, slot })
        .collect();
    (
        view.revision,
        TextureSlotMapping {
            selection: profile.selection,
            nominal_colors: profile.colors.into_iter().map(Some).collect(),
            assignments,
        },
    )
}

#[test]
fn engineering_save_before_first_projection_retains_distinct_equal_swatch_spools() {
    let dir = tempfile::tempdir().unwrap();
    let source = profile_archive(&dir.path().join("source.3mf"), 0);
    let mut mesh = MeshModel::new();
    mesh.vertices = vec![[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.]];
    mesh.faces = vec![[0, 1, 2], [0, 2, 3]];
    mesh.segment_labels = vec![7, 8];
    let grey = [170, 187, 204, 255];
    mesh.source_material_colors = vec![
        Some([255, 0, 0, 255]),
        Some([0, 0, 255, 255]),
        Some(grey),
        Some(grey),
    ];
    mesh.source_material_slots = vec![3, 4];
    mesh.face_colors = vec![grey; 2];
    let output = dir.path().join("saved.3mf");
    write_project_3mf(
        &[ProjectPlate {
            name: "physical".into(),
            mesh: &mesh,
        }],
        0,
        &output,
        None,
        Some(&source),
        ProjectWritePurpose::EngineeringSave,
        &|_, _| {},
    )
    .unwrap();
    let mut archive = Package::open(&output).unwrap();
    let settings: serde_json::Value =
        serde_json::from_slice(&archive.read("Metadata/project_settings.config").unwrap()).unwrap();
    assert_eq!(
        settings["filament_settings_id"],
        serde_json::json!(["custom red", "custom blue", "custom grey", "other grey"])
    );
    let xml = String::from_utf8(archive.read("3D/3dmodel.model").unwrap()).unwrap();
    for slot in [3, 4] {
        let tag = format!(
            "paint_color=\"{}\"",
            encode_snapmaker_paint_color(slot).unwrap()
        );
        assert_eq!(xml.matches(&tag).count(), 1);
    }
    let restored = crate::threemf::load_plate(&output, 0, &|_, _| {})
        .unwrap()
        .mesh;
    assert_eq!(restored.source_material_slots, [3, 4]);
}

#[test]
fn projection_preserves_native_and_new_recipes_when_rgbs_collide() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("hybrid.3mf");
    let source = profile_archive(&dir.path().join("source.3mf"), 1);
    let mix = [128, 0, 128, 255];
    let grey = [170, 187, 204, 255];
    let mut mesh = MeshModel::new();
    mesh.vertices = vec![[0., 0., 0.], [1., 0., 0.], [0., 1., 1.], [0., 0., 1.]];
    mesh.faces = vec![[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]];
    mesh.segment_labels = vec![1, 2, 3, 4];
    mesh.source_material_colors = vec![
        Some([255, 0, 0, 255]),
        Some([0, 0, 255, 255]),
        Some(grey),
        Some(grey),
        Some(mix),
    ];
    mesh.source_material_slots = vec![5, 5, 4, 1];
    let sample = GradientSample {
        from: [255, 0, 0, 255],
        to: [0, 0, 255, 255],
        mix: 32768,
        ramp_id: 0,
    };
    mesh.face_colors = vec![mix, mix, grey, sample.rgba()];
    mesh.gradient_faces.insert(3, sample);
    mesh.projection_faces.insert(0);
    mesh.source_presets = Some(Ok(source.clone()));

    let (revision, mapping) = confirmed(&mesh, 3);
    let mut other_profile = mapping.clone();
    other_profile.selection.machine_id = "snapmaker_u1".into();
    mesh.texture_slot_mapping = Some(other_profile);
    assert!(preview(&mesh).unwrap().accepted.is_none());
    mesh.texture_slot_mapping = None;
    for incompatible in [0, 1, 2, 3] {
        let mut bad = mapping.clone();
        match incompatible {
            0 => bad.selection.machine_id = "other".into(),
            1 => bad.selection.nozzle_diameter = "0.6".into(),
            2 => bad.selection.filament_names.swap(2, 3),
            _ => bad.nominal_colors.swap(0, 1),
        }
        assert!(TextureExportSnapshot::build(&mesh, &revision, &bad)
            .err()
            .unwrap()
            .contains("conflicts"));
    }
    mesh.source_presets = Some(Ok(profile_archive(&dir.path().join("too-many.3mf"), 61)));
    let (over_revision, over_mapping) = confirmed(&mesh, 3);
    assert!(
        TextureExportSnapshot::build(&mesh, &over_revision, &over_mapping)
            .err()
            .unwrap()
            .contains("64-slot limit")
    );
    mesh.source_presets = Some(Ok(source.clone()));
    let snapshot = TextureExportSnapshot::build(&mesh, &revision, &mapping).unwrap();
    assert_eq!(snapshot.quantized.face_slots, [3, 5, 4, 6]);
    assert_eq!(snapshot.definitions.split(';').count(), 2);
    // A later gradient stroke can take the last RGB-owned face. The same
    // physical and virtual spool table is still required on the remaining faces.
    let mut painted = mesh
        .with_projection(
            &mesh.vertices,
            &mesh.faces,
            &[0, 1, 2, 3],
            &mesh.face_colors,
            &[true, false, false, false],
        )
        .unwrap();
    painted.apply_gradient(
        &[(0, sample)],
        crate::mesh::history::GradientContext {
            tool: crate::mesh::history::GradientTool::Brush,
            stops: vec![sample.from, sample.to].into(),
            points: Box::new([]),
            radius: 2.0,
            whole_region: false,
        },
    );
    assert!(painted.projection_faces.is_empty());
    let (no_rows_revision, no_rows_mapping) = confirmed(&painted, 3);
    assert!(no_rows_mapping.assignments.is_empty());
    let no_rows =
        TextureExportSnapshot::build(&painted, &no_rows_revision, &no_rows_mapping).unwrap();
    assert_eq!(no_rows.quantized.face_slots[1..3], [5, 4]);
    assert!(no_rows.quantized.face_slots[0] > 5);
    let plate = ProjectPlate {
        name: "hybrid".into(),
        mesh: &mesh,
    };
    write_mapped_texture_3mf(&plate, &path, &snapshot, &|_, _| {}).unwrap();
    let mut out = Package::open(&path).unwrap();
    let model = String::from_utf8(out.read("3D/3dmodel.model").unwrap()).unwrap();
    for slot in [3, 5, 4, 6] {
        let tag = format!(
            "paint_color=\"{}\"",
            encode_snapmaker_paint_color(slot).unwrap()
        );
        assert_eq!(model.matches(&tag).count(), 1, "{tag}");
    }
    let cfg: serde_json::Value =
        serde_json::from_slice(&out.read("Metadata/project_settings.config").unwrap()).unwrap();
    assert_eq!(cfg["filament_settings_id"][3], "other grey");
    assert_eq!(
        cfg["mixed_filament_definitions"].as_str().unwrap(),
        snapshot.definitions
    );

    // Save does not require confirmation, and retains the original source-slot table.
    let saved = dir.path().join("unconfirmed.3mf");
    write_project_3mf(
        &[plate],
        0,
        &saved,
        None,
        Some(&source),
        ProjectWritePurpose::EngineeringSave,
        &|_, _| {},
    )
    .unwrap();
    let restored = crate::threemf::load_plate(&saved, 0, &|_, _| {})
        .unwrap()
        .mesh;
    assert_eq!(restored.projection_faces, mesh.projection_faces);
    assert_eq!(restored.segment_labels, mesh.segment_labels);
    assert_eq!(restored.source_material_slots, mesh.source_material_slots);
    assert_eq!(restored.gradient_faces, mesh.gradient_faces);
    assert!(restored.texture_slot_mapping.is_none());
}

#[cfg(feature = "desktop")]
#[test]
#[ignore = "needs CYM_PROJECTION_NATIVE_3MF mixed cylinder and CYM_PROJECTION_QA_DIR"]
fn bake_save_reopen_and_export_real_mixed_cylinder() {
    use crate::mesh::projection::{
        bake_projection, decode_projection_image, ProjectionInput, ProjectionMode, ProjectionParams,
    };
    let input = std::path::PathBuf::from(std::env::var_os("CYM_PROJECTION_NATIVE_3MF").unwrap());
    let dir = std::path::PathBuf::from(std::env::var_os("CYM_PROJECTION_QA_DIR").unwrap());
    let source = SourcePresets::read(&input).unwrap().unwrap();
    let mut mesh = crate::threemf::load_plate(&input, 0, &|_, _| {})
        .unwrap()
        .mesh;
    mesh.source_presets = Some(Ok(source.clone()));
    let center = std::array::from_fn(|i| (mesh.bbox.min[i] + mesh.bbox.max[i]) * 0.5);
    let params = ProjectionParams {
        mode: ProjectionMode::Local,
        anchor: center,
        right: [1., 0., 0.],
        up: [0., 0., 1.],
        width_mm: 14.,
        rotation_deg: 0.,
        mirror: false,
        color_limit: 2,
    };
    let image_path = dir.join("decal.png");
    let pixels = image::RgbaImage::from_pixel(8, 8, image::Rgba([10u8, 255, 210, 255]));
    pixels.save(&image_path).unwrap();
    let image = decode_projection_image(&std::fs::read(&image_path).unwrap()).unwrap();
    let baked = bake_projection(
        &ProjectionInput {
            vertices: &mesh.vertices,
            faces: &mesh.faces,
            face_colors: &mesh.face_colors,
            hidden: &[],
        },
        &image,
        &params,
        200_000,
        &false.into(),
    )
    .unwrap();
    let projected = mesh
        .with_projection(
            &baked.vertices,
            &baked.faces,
            &baked.parents,
            &baked.face_colors,
            &baked.covered,
        )
        .unwrap();
    let saved = dir.join("engineering.3mf");
    write_project_3mf(
        &[ProjectPlate {
            name: "Cylinder".into(),
            mesh: &projected,
        }],
        0,
        &saved,
        None,
        Some(&source),
        ProjectWritePurpose::EngineeringSave,
        &|_, _| {},
    )
    .unwrap();
    std::fs::remove_file(&image_path).unwrap();
    let mut restored = crate::threemf::load_plate(&saved, 0, &|_, _| {})
        .unwrap()
        .mesh;
    restored.source_presets = Some(Ok(SourcePresets::read(&saved).unwrap().unwrap()));
    assert_eq!(restored.projection_faces, projected.projection_faces);
    assert_eq!(
        restored.source_material_slots,
        projected.source_material_slots
    );
    assert_eq!(restored.segment_labels, projected.segment_labels);
    assert_eq!(restored.face_colors, projected.face_colors);
    assert!(restored
        .seek_edit(restored.history.undo_depth() - 1)
        .is_some());
    assert_eq!(
        restored.source_material_slots,
        baked
            .parents
            .iter()
            .map(|&parent| mesh.source_material_slots[parent as usize])
            .collect::<Vec<_>>()
    );
    assert!(restored.projection_faces.is_empty());
    assert_eq!(
        restored.face_colors,
        baked
            .parents
            .iter()
            .map(|&parent| mesh.face_colors[parent as usize])
            .collect::<Vec<_>>()
    );
    assert!(restored
        .seek_edit(restored.history.undo_depth() + 1)
        .is_some());
    assert_eq!(
        restored.source_material_slots,
        projected.source_material_slots
    );
    assert_eq!(restored.projection_faces, projected.projection_faces);
    assert_eq!(restored.face_colors, projected.face_colors);
    let (revision, mapping) = confirmed(&restored, 4);
    let snapshot = TextureExportSnapshot::build(&restored, &revision, &mapping).unwrap();
    for (face, &slot) in snapshot.quantized.face_slots.iter().enumerate() {
        assert_eq!(
            slot,
            if restored.projection_faces.contains(&(face as u32)) {
                4
            } else {
                restored.source_material_slots[face]
            }
        );
    }
    let output = dir.join("print.3mf");
    write_mapped_texture_3mf(
        &ProjectPlate {
            name: "Cylinder".into(),
            mesh: &restored,
        },
        &output,
        &snapshot,
        &|_, _| {},
    )
    .unwrap();
    let mut reopened = crate::commands::workspace::Workspace::new();
    reopened.open_project(&output, &|_, _| {}).unwrap();
    let plate = reopened.tabs[0].mesh.as_ref().unwrap();
    assert_eq!(
        preview(plate).unwrap().accepted,
        Some(snapshot.mapping.clone())
    );
    println!(
        "original={} refined={} projected={} bbox={:?}..{:?} definitions={}",
        mesh.faces.len(),
        restored.faces.len(),
        restored.projection_faces.len(),
        mesh.bbox.min,
        mesh.bbox.max,
        snapshot.definitions
    );
}

#[test]
#[ignore = "needs CYM_TEXTURE_INPUT (tools/generate_texture_fixture.py)"]
fn imported_glb_keeps_confirmed_rows_after_projection() {
    use crate::mesh::projection::{
        bake_projection, ProjectionInput, ProjectionMode, ProjectionParams,
    };
    let path = std::path::PathBuf::from(std::env::var_os("CYM_TEXTURE_INPUT").unwrap());
    let texture = crate::mesh::texture::load_texture(&path, 3, &false.into()).unwrap();
    let mut mesh = MeshModel::new();
    mesh.vertices = texture.vertices;
    mesh.faces = texture.faces;
    mesh.face_colors = texture.face_colors;
    mesh.segment_labels = vec![0; mesh.faces.len()];
    mesh.texture_painting = true;
    mesh.compute_bbox();
    let view = preview(&mesh).unwrap();
    let first = TextureSlotMapping {
        selection: super::presets::ExportSelection {
            machine_id: "snapmaker_u1".into(),
            nozzle_diameter: "0.4".into(),
            process_name: "0.20 Standard @Snapmaker U1 (0.4 nozzle)".into(),
            filament_names: vec!["Generic PLA".into(); 4],
            target_slicer: "snapmaker_orca".into(),
        },
        nominal_colors: vec![None; 4],
        assignments: view
            .rows
            .iter()
            .enumerate()
            .map(|(i, r)| TextureColorAssignment {
                rgb: r.rgb,
                slot: i as u8 + 1,
            })
            .collect(),
    };
    mesh.texture_slot_mapping = Some(
        TextureExportSnapshot::build(&mesh, &view.revision, &first)
            .unwrap()
            .mapping,
    );
    let image = image::RgbaImage::from_pixel(4, 4, image::Rgba([12, 34, 56, 255]));
    let decal = bake_projection(
        &ProjectionInput {
            vertices: &mesh.vertices,
            faces: &mesh.faces,
            face_colors: &mesh.face_colors,
            hidden: &[],
        },
        &image,
        &ProjectionParams {
            mode: ProjectionMode::Local,
            anchor: std::array::from_fn(|i| (mesh.bbox.min[i] + mesh.bbox.max[i]) * 0.5),
            right: [1., 0., 0.],
            up: [0., 0., 1.],
            width_mm: 8.,
            rotation_deg: 0.,
            mirror: false,
            color_limit: 1,
        },
        200_000,
        &false.into(),
    )
    .unwrap();
    let projected = mesh
        .with_projection(
            &decal.vertices,
            &decal.faces,
            &decal.parents,
            &decal.face_colors,
            &decal.covered,
        )
        .unwrap();
    let view = preview(&projected).unwrap();
    assert_eq!(view.rows.len(), 4);
    let mut next = view.accepted.unwrap();
    assert_eq!(next.assignments, first.assignments);
    next.assignments.push(TextureColorAssignment {
        rgb: decal.palette[0],
        slot: 4,
    });
    let snapshot = TextureExportSnapshot::build(&projected, &view.revision, &next).unwrap();
    let dir = tempfile::tempdir().unwrap();
    let output = std::env::var_os("CYM_PROJECTION_QA_DIR")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| dir.path().to_owned())
        .join("glb-projected.3mf");
    write_mapped_texture_3mf(
        &ProjectPlate {
            name: "GLB".into(),
            mesh: &projected,
        },
        &output,
        &snapshot,
        &|_, _| {},
    )
    .unwrap();
    let loaded = crate::threemf::load_plate(&output, 0, &|_, _| {})
        .unwrap()
        .mesh;
    assert!(loaded.texture_painting);
    assert_eq!(loaded.projection_faces, projected.projection_faces);
    assert_eq!(loaded.texture_slot_mapping, Some(snapshot.mapping));
    for (face, &slot) in snapshot.quantized.face_slots.iter().enumerate() {
        if projected.projection_faces.contains(&(face as u32)) {
            assert_eq!(slot, 4);
        } else {
            let [r, g, b, _] = projected.face_colors[face];
            assert_eq!(
                slot,
                first
                    .assignments
                    .iter()
                    .find(|a| a.rgb == [r, g, b])
                    .unwrap()
                    .slot
            );
        }
    }
}
