//! 3MF writer for Orca-based slicers, including Anycubic Slicer Next.
//!
//! The previous revision emitted the 3MF core `basematerials` resource with
//! `displaycolor` entries and referenced them from each triangle through
//! `pid`/`p1`. That is the standards-compliant way to colour a mesh, and it is
//! also completely inert here: an audit of `libslic3r/Format/` in both the
//! upstream stock tree and the Snapmaker fork found no reader for
//! `basematerials`, and `bbs_3mf.cpp` explicitly discards `pid`/`p1`/`p2`/`p3`
//! while parsing triangles. Files written that way opened as a single grey
//! blob.
//!
//! The channel those slicers actually read is the private `paint_color`
//! attribute on `<triangle>`, which stores an extruder slot index rather than
//! a colour. The slot is resolved to RGB through `filament_colour` in
//! `Metadata/project_settings.config`, so both pieces have to be written
//! together or the colours fall back to whatever preset the user has loaded.

use super::paint_color::{encode_paint_color, MAX_ANYCUBIC_EXTRUDER_SLOT, MAX_EXTRUDER_SLOT};
use super::presets::{ExportSelection, ResolvedSelection, ANYCUBIC_SLICER_NEXT};
use super::project_config::{
    build_anycubic_filament_config, build_filament_profile_config, build_machine_profile_config,
    build_process_profile_config, build_project_settings_config, build_selected_filament_config,
    build_selected_machine_config, build_selected_process_config, filament_preset_path,
    MACHINE_PRESET_PATH, PROCESS_PRESET_PATH,
};
use super::quantize::{quantize_face_colors, Quantized};
use crate::mesh::model::MeshModel;
use quick_xml::events::{BytesDecl, BytesEnd, BytesStart, Event};
use quick_xml::Writer;
use std::io::Cursor;
use std::path::Path;

/// 3MF core namespace. The 2013/01 URI the previous revision used is the
/// *specification* URI, not the schema namespace; readers matching on the
/// namespace would reject the document.
const NS_CORE: &str = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02";
/// Namespace declared by BambuStudio-derived writers. Declaring it keeps the
/// document shape identical to files those slicers produce themselves.
const NS_BAMBU: &str = "http://schemas.bambulab.com/package/2021";

const MODEL_PATH: &str = "3D/3dmodel.model";
const PROJECT_CONFIG_PATH: &str = "Metadata/project_settings.config";

pub fn palette_for_3mf(mesh: &MeshModel, target: Option<&str>) -> Quantized {
    if mesh.face_colors.is_empty() {
        return Quantized {
            palette: vec![[200, 200, 200]],
            face_slots: vec![1u8; mesh.faces.len()],
        };
    }
    let limit = if target == Some(ANYCUBIC_SLICER_NEXT) {
        // Above the device's maximum, the extra entry makes the selection
        // fail instead of silently merging colours to fit an Anycubic printer.
        MAX_ANYCUBIC_EXTRUDER_SLOT + 1
    } else {
        MAX_EXTRUDER_SLOT
    };
    quantize_face_colors(&mesh.face_colors, usize::from(limit))
}

/// Export mesh with per-face colours to a 3MF file readable by OrcaSlicer and
/// Snapmaker Orca.
///
/// `selection` is the machine / process / filament combination the user picked
/// in the export dialog. `None` falls back to the built-in generic profile,
/// which keeps old exports working but does not make the slicer recognise the
/// machine (see `presets.rs`).
pub fn export_3mf(
    mesh: &MeshModel,
    output_path: &Path,
    selection: Option<&ExportSelection>,
    progress: &dyn Fn(f32, &str),
) -> Result<(), String> {
    let quantized = palette_for_3mf(mesh, selection.map(|s| s.target_slicer.as_str()));

    if quantized.face_slots.len() != mesh.faces.len() {
        return Err(format!(
            "colour quantisation produced {} slots for {} faces",
            quantized.face_slots.len(),
            mesh.faces.len()
        ));
    }

    // Resolve the user's pick against the preset library. A dangling name is
    // an error the dialog should have prevented; failing here is better than
    // silently writing a file that opens with the wrong machine.
    let resolved: Option<ResolvedSelection<'_>> = match selection {
        Some(sel) => Some(
            sel.resolve(quantized.palette.len())
                .map_err(|e| format!("export selection: {}", e))?,
        ),
        None => None,
    };

    let anycubic = resolved
        .as_ref()
        .filter(|sel| sel.target_slicer == ANYCUBIC_SLICER_NEXT);
    let placement = if let Some(sel) = anycubic {
        // Project import keeps the build transform. Place the mesh at this
        // variant's bed center and put its lowest point on the build surface.
        let [bed_x, bed_y] = sel.variant.bed_center.ok_or("Anycubic preset has no printable area")?;
        let center = |axis: usize| {
            (f64::from(mesh.bbox.min[axis]) + f64::from(mesh.bbox.max[axis])) / 2.0
        };
        Some([bed_x - center(0), bed_y - center(1), -f64::from(mesh.bbox.min[2])])
    } else {
        None
    };
    let model_xml = build_model_xml(mesh, &quantized.face_slots, placement)?;
    progress(0.55, "3mf:model");
    let project_config =
        build_project_settings_config(&quantized.palette, resolved.as_ref());
    progress(0.65, "3mf:config");
    let content_types = build_content_types();
    let rels = build_rels();

    let file = std::fs::File::create(output_path)
        .map_err(|e| format!("Failed to create file: {}", e))?;
    let mut zip = zip::ZipWriter::new(file);

    let options = zip::write::SimpleFileOptions::default()
        .compression_method(zip::CompressionMethod::Deflated);

    let mut entries: Vec<(String, String)> = vec![
        (MODEL_PATH.to_string(), model_xml),
        (PROJECT_CONFIG_PATH.to_string(), project_config),
        ("[Content_Types].xml".to_string(), content_types),
        ("_rels/.rels".to_string(), rels),
    ];

    match &resolved {
        // Embed the chosen presets so the slicer can resolve the project even
        // when the vendor presets are not installed.
        Some(sel) => {
            entries.push((MACHINE_PRESET_PATH.to_string(), build_selected_machine_config(sel)));
            entries.push((PROCESS_PRESET_PATH.to_string(), build_selected_process_config(sel)));
            // Self-contained filament presets: one per slot, named after the
            // real vendor preset so it matches project_settings.filament_settings_id.
            // Without these the spool card is incomplete unless the vendor
            // profile happens to be installed (REFUTE-7, superseded).
            for (i, (f, rgb)) in sel
                .filaments
                .iter()
                .zip(quantized.palette.iter())
                .enumerate()
            {
                let slot = (i + 1) as u8;
                let config = if anycubic.is_some() {
                    build_anycubic_filament_config(f, &sel.variant.preset_name, *rgb)
                } else {
                    build_selected_filament_config(f, slot, *rgb)
                };
                entries.push((filament_preset_path(slot), config));
            }
        }
        // Generic path: keep the original 1 + N layout (machine + process +
        // one filament preset per slot).
        None => {
            let machine_config = build_machine_profile_config();
            let process_config = build_process_profile_config();
            entries.push((MACHINE_PRESET_PATH.to_string(), machine_config));
            entries.push((PROCESS_PRESET_PATH.to_string(), process_config));
            for (i, rgb) in quantized.palette.iter().enumerate() {
                let slot = (i + 1) as u8;
                let slot_rgb = [rgb[0], rgb[1], rgb[2]];
                entries.push((
                    filament_preset_path(slot),
                    build_filament_profile_config(slot, slot_rgb),
                ));
            }
        }
    }

    progress(0.7, "3mf:zip");
    for (path, body) in &entries {
        zip.start_file(path.as_str(), options)
            .map_err(|e| format!("Failed to create {} entry: {}", path, e))?;
        std::io::Write::write_all(&mut zip, body.as_bytes())
            .map_err(|e| format!("Failed to write {}: {}", path, e))?;
    }

    zip.finish()
        .map_err(|e| format!("Failed to finalize ZIP: {}", e))?;
    progress(0.97, "3mf:zip");

    Ok(())
}

/// Build `3D/3dmodel.model`.
///
/// `face_slots` is parallel to `mesh.faces` and holds 1-based extruder slots.
/// Every face gets an explicit `paint_color`, including slot 1: leaving it off
/// would make the face inherit the volume's default extruder, and nothing in
/// this writer guarantees that default is 1.
fn build_model_xml(
    mesh: &MeshModel,
    face_slots: &[u8],
    anycubic_placement: Option<[f64; 3]>,
) -> Result<String, String> {
    let mut writer = Writer::new(Cursor::new(Vec::new()));

    writer
        .write_event(Event::Decl(BytesDecl::new("1.0", Some("UTF-8"), None)))
        .map_err(|e| e.to_string())?;

    let mut model_elem = BytesStart::new("model");
    model_elem.push_attribute(("unit", "millimeter"));
    model_elem.push_attribute(("xml:lang", "en-US"));
    model_elem.push_attribute(("xmlns", NS_CORE));
    model_elem.push_attribute(("xmlns:BambuStudio", NS_BAMBU));
    writer
        .write_event(Event::Start(model_elem))
        .map_err(|e| e.to_string())?;

    if anycubic_placement.is_some() {
        // Anycubic gates project settings on the Orca/Bambu Application tag.
        // Orca 2.2.0 is the project dialect used by Anycubic Slicer Next 1.3.
        writer
            .create_element("metadata")
            .with_attribute(("name", "Application"))
            .write_text_content(quick_xml::events::BytesText::new("OrcaSlicer-2.2.0"))
            .map_err(|e| e.to_string())?;
        writer
            .create_element("metadata")
            .with_attribute(("name", "BambuStudio:3mfVersion"))
            .write_text_content(quick_xml::events::BytesText::new("1"))
            .map_err(|e| e.to_string())?;
    }

    writer
        .write_event(Event::Start(BytesStart::new("resources")))
        .map_err(|e| e.to_string())?;

    let mut obj_elem = BytesStart::new("object");
    obj_elem.push_attribute(("id", "1"));
    obj_elem.push_attribute(("type", "model"));
    writer
        .write_event(Event::Start(obj_elem))
        .map_err(|e| e.to_string())?;

    writer
        .write_event(Event::Start(BytesStart::new("mesh")))
        .map_err(|e| e.to_string())?;

    writer
        .write_event(Event::Start(BytesStart::new("vertices")))
        .map_err(|e| e.to_string())?;
    for v in &mesh.vertices {
        let mut vert_elem = BytesStart::new("vertex");
        vert_elem.push_attribute(("x", format!("{:.6}", v[0]).as_str()));
        vert_elem.push_attribute(("y", format!("{:.6}", v[1]).as_str()));
        vert_elem.push_attribute(("z", format!("{:.6}", v[2]).as_str()));
        writer
            .write_event(Event::Empty(vert_elem))
            .map_err(|e| e.to_string())?;
    }
    writer
        .write_event(Event::End(BytesEnd::new("vertices")))
        .map_err(|e| e.to_string())?;

    // Triangles are emitted in face order. The reader indexes its
    // mmu_segmentation array by triangle position, so this order is the
    // contract between the two sides.
    writer
        .write_event(Event::Start(BytesStart::new("triangles")))
        .map_err(|e| e.to_string())?;
    for (i, face) in mesh.faces.iter().enumerate() {
        let mut tri_elem = BytesStart::new("triangle");
        tri_elem.push_attribute(("v1", face[0].to_string().as_str()));
        tri_elem.push_attribute(("v2", face[1].to_string().as_str()));
        tri_elem.push_attribute(("v3", face[2].to_string().as_str()));
        if let Some(encoded) = encode_paint_color(face_slots[i]) {
            tri_elem.push_attribute(("paint_color", encoded.as_str()));
        }
        writer
            .write_event(Event::Empty(tri_elem))
            .map_err(|e| e.to_string())?;
    }
    writer
        .write_event(Event::End(BytesEnd::new("triangles")))
        .map_err(|e| e.to_string())?;

    writer
        .write_event(Event::End(BytesEnd::new("mesh")))
        .map_err(|e| e.to_string())?;
    writer
        .write_event(Event::End(BytesEnd::new("object")))
        .map_err(|e| e.to_string())?;
    writer
        .write_event(Event::End(BytesEnd::new("resources")))
        .map_err(|e| e.to_string())?;

    writer
        .write_event(Event::Start(BytesStart::new("build")))
        .map_err(|e| e.to_string())?;
    let mut item_elem = BytesStart::new("item");
    item_elem.push_attribute(("objectid", "1"));
    let transform;
    if let Some([x, y, z]) = anycubic_placement {
        transform = format!("1 0 0 0 1 0 0 0 1 {x:.6} {y:.6} {z:.6}");
        item_elem.push_attribute(("transform", transform.as_str()));
    }
    writer
        .write_event(Event::Empty(item_elem))
        .map_err(|e| e.to_string())?;
    writer
        .write_event(Event::End(BytesEnd::new("build")))
        .map_err(|e| e.to_string())?;

    writer
        .write_event(Event::End(BytesEnd::new("model")))
        .map_err(|e| e.to_string())?;

    let result = writer.into_inner().into_inner();
    String::from_utf8(result).map_err(|e| format!("UTF-8 error: {}", e))
}

/// Mirrors what `_add_content_types_file_to_archive` writes in `bbs_3mf.cpp`.
/// Note that `.config` is deliberately absent there too; the reader locates
/// `project_settings.config` by path, not by content type.
fn build_content_types() -> String {
    r#"<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
 <Default Extension="png" ContentType="image/png"/>
 <Default Extension="gcode" ContentType="text/x.gcode"/>
</Types>"#
        .to_string()
}

fn build_rels() -> String {
    r#"<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>"#
        .to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mesh::model::MeshModel;

    /// Two triangles sharing an edge. Only the fields the writer touches are
    /// populated; the spatial indices stay empty because export never queries
    /// them.
    fn two_face_mesh(colors: Vec<[u8; 4]>) -> MeshModel {
        let mut mesh = MeshModel::new();
        mesh.vertices = vec![
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [1.0, 1.0, 0.0],
        ];
        mesh.faces = vec![[0u32, 1, 2], [1, 3, 2]];
        mesh.face_colors = colors;
        mesh
    }

    fn kobra_s1_selection() -> ExportSelection {
        ExportSelection {
            machine_id: "anycubic_kobra_s1".into(),
            nozzle_diameter: "0.4".into(),
            process_name: "0.20mm Standard @Anycubic Kobra S1 0.4 nozzle".into(),
            filament_names: ["PLA", "PLA High Speed", "PLA Matte", "PLA Silk"]
                .map(|material| format!("Anycubic {material} @Anycubic Kobra S1 0.4 nozzle"))
                .into(),
            target_slicer: "anycubic_slicer_next".into(),
        }
    }

    #[test]
    fn anycubic_project_keeps_palette_and_filaments_in_paint_slot_order() {
        use std::io::Read;

        let mut mesh = two_face_mesh(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        for vertex in &mut mesh.vertices {
            vertex[0] += 4.0;
            vertex[1] -= 2.0;
            vertex[2] -= 3.0;
        }
        mesh.compute_bbox();
        let selection = kobra_s1_selection();
        let path = std::env::temp_dir().join(format!("cym-anycubic-{}.3mf", std::process::id()));
        export_3mf(&mesh, &path, Some(&selection), &|_, _| {}).expect("export Kobra S1 project");
        let mut zip = zip::ZipArchive::new(std::fs::File::open(&path).unwrap()).unwrap();
        let mut read = |name: &str| {
            let mut body = String::new();
            zip.by_name(name).unwrap().read_to_string(&mut body).unwrap();
            body
        };
        let model = read(MODEL_PATH);
        let config: serde_json::Value = serde_json::from_str(&read(PROJECT_CONFIG_PATH)).unwrap();
        drop(zip);
        std::fs::remove_file(path).unwrap();

        assert!(model.contains(r#"<metadata name="Application">OrcaSlicer-2.2.0</metadata>"#));
        assert!(model.contains(r#"<metadata name="BambuStudio:3mfVersion">1</metadata>"#));
        assert!(model.contains(r#"transform="1 0 0 0 1 0 0 0 1 120.500000 126.500000 3.000000""#));
        assert!(model.contains(r#"v1="0" v2="1" v3="2" paint_color="8""#));
        assert!(model.contains(r#"v1="1" v2="3" v3="2" paint_color="4""#));
        assert_eq!(config["printer_model"], "Anycubic Kobra S1");
        assert_eq!(config["nozzle_diameter"], serde_json::json!(["0.4"]));
        assert_eq!(config["single_extruder_multi_material"], "1");
        assert_eq!(config["enable_prime_tower"], "1");
        assert!(config.get("retraction_distances_when_cut").is_none());
        assert_eq!(config["filament_colour"], serde_json::json!(["#0000FF", "#FF0000"]));
        assert_eq!(config["filament_settings_id"], serde_json::json!(selection.filament_names[..2]));
    }

    #[test]
    fn anycubic_rejects_colours_exceeding_the_machine_limit_before_creating_a_file() {
        let mut mesh = two_face_mesh(vec![[0, 0, 0, 255], [1, 0, 0, 255]]);
        mesh.faces.extend([[0, 1, 2]; 7]);
        mesh.face_colors.extend((2..9).map(|i| [i, 0, 0, 255]));
        let path = std::env::temp_dir().join(format!("cym-anycubic-limit-{}.3mf", std::process::id()));
        let error = export_3mf(&mesh, &path, Some(&kobra_s1_selection()), &|_, _| {}).unwrap_err();
        assert!(error.contains("supports up to 8 filament slots"), "{error}");
        assert!(!path.exists());
    }

    /// Generate a closed curved sample with four horizontal paint regions.
    /// CYM_ANYCUBIC_DENSE_SAMPLE optionally captures the same shape at 1.49M faces.
    #[test]
    #[ignore = "writes a sample file for external slicer verification"]
    fn emit_anycubic_sample() {
        fn banded_model(segments: u32, intervals: u32) -> MeshModel {
            let mut mesh = MeshModel::new();
            let palette = [
                [54, 94, 227, 255],
                [240, 69, 67, 255],
                [70, 185, 100, 255],
                [242, 197, 72, 255],
            ];
            for ring in 0..=intervals {
                let height = ring as f32 / intervals as f32;
                let radius = 9.0 + 2.0 * (std::f32::consts::PI * height).sin();
                for i in 0..segments {
                    let angle = std::f32::consts::TAU * i as f32 / segments as f32;
                    mesh.vertices.push([radius * angle.cos(), radius * angle.sin(), 16.0 * height]);
                }
            }
            for ring in 0..intervals {
                let colour = palette[(ring * 4 / intervals) as usize];
                for i in 0..segments {
                    let a = ring * segments + i;
                    let b = ring * segments + (i + 1) % segments;
                    mesh.faces.extend([[a, b, a + segments], [b, b + segments, a + segments]]);
                    mesh.face_colors.extend([colour; 2]);
                }
            }
            let top_ring = intervals * segments;
            let bottom = top_ring + segments;
            let top = bottom + 1;
            mesh.vertices.extend([[0.0, 0.0, 0.0], [0.0, 0.0, 16.0]]);
            for i in 0..segments {
                let next = (i + 1) % segments;
                mesh.faces.extend([[bottom, next, i], [top, top_ring + i, top_ring + next]]);
                mesh.face_colors.extend([palette[0], palette[3]]);
            }
            mesh.compute_bbox();
            mesh
        }

        let selection = kobra_s1_selection();
        let sample = std::path::Path::new("../examples/anycubic_kobra_s1_four_colour.3mf");
        export_3mf(&banded_model(32, 16), sample, Some(&selection), &|_, _| {}).unwrap();
        if let Some(path) = std::env::var_os("CYM_ANYCUBIC_DENSE_SAMPLE") {
            let dense = banded_model(1000, 744);
            assert_eq!(dense.faces.len(), 1_490_000);
            export_3mf(&dense, Path::new(&path), Some(&selection), &|_, _| {}).unwrap();
        }
    }

    fn model_xml_of(colors: Vec<[u8; 4]>) -> String {
        let mesh = two_face_mesh(colors);
        let quantized = quantize_face_colors(&mesh.face_colors, MAX_EXTRUDER_SLOT as usize);
        build_model_xml(&mesh, &quantized.face_slots, None).expect("model xml must build")
    }

    #[test]
    fn no_basematerials_or_pid_are_emitted() {
        let xml = model_xml_of(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        assert!(
            !xml.contains("basematerials"),
            "basematerials has no reader and must not be written"
        );
        assert!(
            !xml.contains("displaycolor"),
            "displaycolor has no reader and must not be written"
        );
        assert!(
            !xml.contains("pid="),
            "pid is discarded by the reader and must not be written"
        );
    }

    #[test]
    fn every_triangle_carries_a_paint_color() {
        let xml = model_xml_of(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        assert_eq!(
            xml.matches("paint_color=").count(),
            2,
            "each of the two faces needs its own slot"
        );
    }

    #[test]
    fn distinct_colours_land_on_distinct_slots() {
        let mesh = two_face_mesh(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        let quantized = quantize_face_colors(&mesh.face_colors, MAX_EXTRUDER_SLOT as usize);
        assert_ne!(quantized.face_slots[0], quantized.face_slots[1]);
    }

    #[test]
    fn uses_the_core_2015_namespace() {
        let xml = model_xml_of(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        assert!(xml.contains("3dmanufacturing/core/2015/02"));
        assert!(!xml.contains("3dmanufacturing/2013/01\""));
    }

    #[test]
    fn triangle_order_matches_face_order() {
        let mesh = two_face_mesh(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        let quantized = quantize_face_colors(&mesh.face_colors, MAX_EXTRUDER_SLOT as usize);
        let xml = build_model_xml(&mesh, &quantized.face_slots, None).unwrap();
        let first = xml.find("v1=\"0\"").expect("face 0 must be present");
        let second = xml.find("v1=\"1\"").expect("face 1 must be present");
        assert!(
            first < second,
            "the reader indexes segmentation by triangle position, so face order is load bearing"
        );
    }

    #[test]
    fn a_full_export_round_trips_through_a_real_zip() {
        let mesh = two_face_mesh(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        let dir = std::env::temp_dir().join("cym-3mf-test");
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("roundtrip.3mf");

        export_3mf(&mesh, &path, None, &|_, _| {}).expect("export must succeed");

        let file = std::fs::File::open(&path).unwrap();
        let mut archive = zip::ZipArchive::new(file).expect("output must be a valid zip");
        let names: Vec<String> = archive.file_names().map(|s| s.to_string()).collect();
        for expected in [
            MODEL_PATH,
            PROJECT_CONFIG_PATH,
            MACHINE_PRESET_PATH,
            PROCESS_PRESET_PATH,
            "[Content_Types].xml",
            "_rels/.rels",
            // Two palette entries, two filament preset files.
            "Metadata/filament_settings_1.config",
            "Metadata/filament_settings_2.config",
        ] {
            assert!(
                names.iter().any(|n| n == expected),
                "{} is missing from the archive",
                expected
            );
        }

        // The embedded machine preset MUST carry `printer_settings_id`, because
        // bbs_3mf.cpp:2596 returns early otherwise and the preset is silently
        // dropped. Same invariant for `print_settings_id` and
        // `filament_settings_id`.
        let mut f = archive
            .by_name(MACHINE_PRESET_PATH)
            .expect("machine preset must be present");
        let mut body = String::new();
        std::io::Read::read_to_string(&mut f, &mut body).unwrap();
        let parsed: serde_json::Value = serde_json::from_str(&body).unwrap();
        assert_eq!(parsed["printer_settings_id"], "Generic Printer");

        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn a_selected_export_embeds_the_vendor_machine_and_process_presets() {
        let mesh = two_face_mesh(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        let dir = std::env::temp_dir().join("cym-3mf-test");
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("roundtrip-selected.3mf");

        let sel = crate::export::presets::ExportSelection {
            machine_id: "snapmaker_u1".into(),
            nozzle_diameter: "0.4".into(),
            process_name: "0.20 Standard @Snapmaker U1 (0.4 nozzle)".into(),
            filament_names: vec!["Generic PLA".into()],
            target_slicer: "orcaslicer".into(),
        };

        export_3mf(&mesh, &path, Some(&sel), &|_, _| {}).expect("selected export must succeed");

        let file = std::fs::File::open(&path).unwrap();
        let mut archive = zip::ZipArchive::new(file).expect("output must be a valid zip");
        let names: Vec<String> = archive.file_names().map(|s| s.to_string()).collect();

        // Selected path: machine + process + one self-contained filament
        // preset per slot (REFUTE-7 superseded — the file must be complete even
        // without the vendor profile installed).
        for expected in [
            MACHINE_PRESET_PATH,
            PROCESS_PRESET_PATH,
            "Metadata/filament_settings_1.config",
        ] {
            assert!(names.iter().any(|n| n == expected), "{} missing", expected);
        }

        // The embedded filament file uses the real vendor preset name, matching
        // project_settings.filament_settings_id so Orca resolves it.
        let mut body = String::new();
        {
            let mut f = archive
                .by_name("Metadata/filament_settings_1.config")
                .expect("filament preset must be present");
            std::io::Read::read_to_string(&mut f, &mut body).unwrap();
        }
        let filament: serde_json::Value = serde_json::from_str(&body).unwrap();
        assert_eq!(filament["name"], "Generic PLA");
        assert_eq!(filament["filament_settings_id"], serde_json::json!(["Generic PLA"]));
        assert_eq!(filament["filament_type"], "PLA");

        let mut body = String::new();
        {
            let mut f = archive
                .by_name(MACHINE_PRESET_PATH)
                .expect("machine preset must be present");
            std::io::Read::read_to_string(&mut f, &mut body).unwrap();
        }
        let machine: serde_json::Value = serde_json::from_str(&body).unwrap();
        // The name Orca's dropdown shows; must equal the project file's ID.
        assert_eq!(machine["printer_settings_id"], "Snapmaker U1 (0.4 nozzle)");
        assert_eq!(machine["printer_model"], "Snapmaker U1");
        assert!(machine.get("machine_start_gcode").is_some());

        let mut body = String::new();
        {
            let mut f = archive
                .by_name(PROJECT_CONFIG_PATH)
                .expect("project config must be present");
            std::io::Read::read_to_string(&mut f, &mut body).unwrap();
        }
        let project: serde_json::Value = serde_json::from_str(&body).unwrap();
        assert_eq!(project["printer_settings_id"], "Snapmaker U1 (0.4 nozzle)");
        // The project's filament reference must match the embedded file's name.
        assert!(
            project["filament_settings_id"]
                .as_array()
                .unwrap()
                .iter()
                .any(|v| v == "Generic PLA"),
            "project filament_settings_id must reference the embedded preset"
        );

        let _ = std::fs::remove_file(&path);
    }

    /// Writes a small multi-colour sample next to the repo's example models so
    /// it can be opened in OrcaSlicer and Snapmaker Orca by hand. Ignored by
    /// default because it leaves a file behind; run with
    /// `cargo test --lib -- --ignored emit_sample`.
    #[test]
    #[ignore]
    fn emit_sample_for_manual_inspection() {
        let mut mesh = MeshModel::new();
        // A 20 mm cube, one colour per face pair.
        let s = 20.0f32;
        mesh.vertices = vec![
            [0.0, 0.0, 0.0],
            [s, 0.0, 0.0],
            [s, s, 0.0],
            [0.0, s, 0.0],
            [0.0, 0.0, s],
            [s, 0.0, s],
            [s, s, s],
            [0.0, s, s],
        ];
        mesh.faces = vec![
            [0, 2, 1],
            [0, 3, 2], // bottom
            [4, 5, 6],
            [4, 6, 7], // top
            [0, 1, 5],
            [0, 5, 4], // front
            [2, 3, 7],
            [2, 7, 6], // back
            [3, 0, 4],
            [3, 4, 7], // left
            [1, 2, 6],
            [1, 6, 5], // right
        ];
        let palette = [
            [255, 0, 0, 255],
            [0, 255, 0, 255],
            [0, 0, 255, 255],
            [255, 255, 0, 255],
            [255, 0, 255, 255],
            [0, 255, 255, 255],
        ];
        mesh.face_colors = (0..12).map(|i| palette[i / 2]).collect();

        let path = std::path::Path::new("../examples/paint_color_sample.3mf");
        let sel = crate::export::presets::ExportSelection {
            machine_id: "snapmaker_u1".into(),
            nozzle_diameter: "0.4".into(),
            process_name: "0.20 Standard @Snapmaker U1 (0.4 nozzle)".into(),
            filament_names: vec!["Generic PLA".into()],
            target_slicer: "orcaslicer".into(),
        };
        export_3mf(&mesh, path, Some(&sel), &|_, _| {}).expect("sample export must succeed");
        println!("wrote sample to {}", path.display());
    }
}
