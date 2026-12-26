//! 3MF writer targeting the BambuStudio / OrcaSlicer / Snapmaker Orca family.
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

use super::gradient::{ColorHistograms, PrintGradients};
use super::paint_color::{encode_paint_color, encode_snapmaker_paint_color, MAX_EXTRUDER_SLOT};
use super::presets::{ExportSelection, ANYCUBIC_MAX_PHYSICAL_SLOTS, ANYCUBIC_SLICER_NEXT};
use super::project_config::{
    build_anycubic_filament_config, build_anycubic_mixed_settings, build_filament_profile_config,
    build_machine_profile_config, build_process_profile_config, build_project_settings_config,
    build_selected_filament_config, build_selected_machine_config, build_selected_process_config,
    filament_preset_path, MACHINE_PRESET_PATH, PROCESS_PRESET_PATH,
};
use super::project_state;
use super::quantize::{
    map_colors_to_palette, quantize_face_colors, quantize_histogram,
    Quantized,
};
use super::source_presets::{GradientPrintMarker, GRADIENT_PRINT_PART};
use super::texture_mapping::TextureExportSnapshot;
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

/// Engineering state this writer owns: the project header (unit + geometry
/// fingerprint), the exact per-face state and the undo history. Versioned and
/// additive — a slicer ignores the whole directory, and the reader drops it
/// whenever the fingerprint does not match the mesh it just assembled.
const ENGINEERING_HEADER_PATH: &str = "Metadata/cym/project.json";
const ENGINEERING_PLATE_PATH: &str = "Metadata/cym/plate_1.bin";
const ENGINEERING_HISTORY_PATH: &str = "Metadata/cym/history_1.bin";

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
    export_3mf_with_source(mesh, output_path, selection, false, progress)
}

/// Save with source preset preservation when editing an imported project.
#[derive(Debug)]
pub struct ProjectExportReport {
    pub history_truncated: Vec<bool>,
    pub omitted_gradient_recipes: usize,
}

pub struct ProjectPlate<'a> {
    pub name: String,
    pub mesh: &'a MeshModel,
}

pub fn export_3mf_with_source(
    mesh: &MeshModel,
    output_path: &Path,
    selection: Option<&ExportSelection>,
    preserve_source: bool,
    progress: &dyn Fn(f32, &str),
) -> Result<(), String> {
    let source = if preserve_source {
        mesh.source_presets
            .as_ref()
            .map(|s| s.as_ref().map_err(Clone::clone))
            .transpose()?
    } else {
        None
    };
    export_project_3mf(
        &[ProjectPlate {
            name: "plate 1".into(),
            mesh,
        }],
        0,
        output_path,
        selection,
        source,
        progress,
    )
    .map(|_| ())
}

/// Saving editing work does not require the mesh to be printable yet.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ProjectWritePurpose {
    EngineeringSave,
    PrintExport,
}

enum ProjectContent<'a> {
    Standard,
    MappedTexture(&'a TextureExportSnapshot),
    Review,
}

/// All plates share one palette and one source preset snapshot.
pub fn export_project_3mf(
    plates: &[ProjectPlate<'_>],
    active_index: usize,
    output_path: &Path,
    selection: Option<&ExportSelection>,
    source: Option<&super::source_presets::SourcePresets>,
    progress: &dyn Fn(f32, &str),
) -> Result<ProjectExportReport, String> {
    write_project_3mf(
        plates,
        active_index,
        output_path,
        selection,
        source,
        ProjectWritePurpose::PrintExport,
        progress,
    )
}

pub fn write_project_3mf(
    plates: &[ProjectPlate<'_>],
    active_index: usize,
    output_path: &Path,
    selection: Option<&ExportSelection>,
    source: Option<&super::source_presets::SourcePresets>,
    purpose: ProjectWritePurpose,
    progress: &dyn Fn(f32, &str),
) -> Result<ProjectExportReport, String> {
    write_project(
        plates,
        active_index,
        output_path,
        selection,
        source,
        purpose,
        ProjectContent::Standard,
        progress,
    )
}

pub(crate) fn write_review_project_3mf(mesh: &MeshModel, output_path: &Path) -> Result<(), String> {
    write_project(
        &[ProjectPlate {
            name: "分区复核".into(),
            mesh,
        }],
        0,
        output_path,
        None,
        None,
        ProjectWritePurpose::EngineeringSave,
        ProjectContent::Review,
        &|_, _| {},
    )
    .map(|_| ())
}

pub(crate) fn write_mapped_texture_3mf(
    plate: &ProjectPlate<'_>,
    output_path: &Path,
    texture: &TextureExportSnapshot,
    progress: &dyn Fn(f32, &str),
) -> Result<ProjectExportReport, String> {
    write_project(
        std::slice::from_ref(plate),
        0,
        output_path,
        None,
        if texture.resolved.is_none() {
            Some(
                plate
                    .mesh
                    .source_presets
                    .as_ref()
                    .and_then(|s| s.as_ref().ok())
                    .ok_or("Could not preserve the source mixed-filament configuration")?,
            )
        } else {
            None
        },
        ProjectWritePurpose::PrintExport,
        ProjectContent::MappedTexture(texture),
        progress,
    )
}

fn write_project(
    plates: &[ProjectPlate<'_>],
    active_index: usize,
    output_path: &Path,
    selection: Option<&ExportSelection>,
    source: Option<&super::source_presets::SourcePresets>,
    purpose: ProjectWritePurpose,
    content: ProjectContent<'_>,
    progress: &dyn Fn(f32, &str),
) -> Result<ProjectExportReport, String> {
    let texture = match content {
        ProjectContent::MappedTexture(texture) => Some(texture),
        _ => None,
    };
    if plates.is_empty() || active_index >= plates.len() {
        return Err("Project has no valid active plate".into());
    }
    if purpose == ProjectWritePurpose::PrintExport
        && texture.is_none()
        && plates
            .iter()
            .any(|p| super::texture_mapping::requires_mapping(p.mesh))
    {
        return Err("Export each texture or projection plate individually to confirm its filament slots. Use Save Project to save all plates together.".into());
    }
    let restored_anycubic = if selection.is_none() && texture.is_none() {
        source.and_then(|preset| {
            let (profile, palette) = preset.anycubic_export_profile()?;
            Some((preset, profile, palette))
        })
    } else {
        None
    };
    let use_default_u1 = purpose == ProjectWritePurpose::EngineeringSave
        && texture.is_none()
        && selection.is_none()
        && source.is_none_or(|preset| preset.is_legacy_cym_generic());
    let default_u1 = use_default_u1.then(super::presets::default_u1);
    let (source, selection) = if let Some((_, selection, _)) = &restored_anycubic {
        (None, Some(selection))
    } else if use_default_u1 {
        (None, default_u1.as_ref())
    } else {
        (source, selection)
    };
    let anycubic_selection = selection.filter(|s| s.target_slicer == ANYCUBIC_SLICER_NEXT);
    let quantized_project;
    let mut gradients = None;
    let mut preserve_source_slots = false;
    let mut native_definitions_len = 0;
    let resolved_project;
    let (quantized, resolved) = if let Some(texture) = texture {
        preserve_source_slots = source.is_some();
        native_definitions_len = texture.native_definitions_len;
        (&texture.quantized, texture.resolved.as_ref())
    } else {
        let colors = project_colors(plates)?;
        let has_gradient = plates
            .iter()
            .any(|plate| !plate.mesh.gradient_faces.is_empty());
        let preserve_native_mix =
            purpose == ProjectWritePurpose::EngineeringSave || selection.is_none();
        let projected = plates.iter().any(|p| {
            p.mesh.tracks_projection_edits()
                || p.mesh.texture_slot_mapping.is_some() && !p.mesh.texture_painting
        });
        let keep_physical = purpose == ProjectWritePurpose::EngineeringSave
            && (projected || source.is_some_and(|preset| preset.uses_u1_physical_tools()));
        let source_palette = if keep_physical {
            source.map(|s| s.physical_palette()).transpose()?
        } else {
            source
                .map(|s| s.mixed_project_palette(preserve_native_mix, has_gradient))
                .transpose()?
                .flatten()
        };
        if let Some((_, profile, original_palette)) = &restored_anycubic {
            let mut palette = original_palette.clone();
            let limit = profile
                .resolve(0)?
                .machine
                .filament_slot_count(&profile.nozzle_diameter);
            if palette.len() < limit && !colors.is_empty() {
                let current = PrintGradients::physical_palette(plates, limit)
                    .unwrap_or_else(|| quantize_project(plates, &colors, limit).palette);
                for color in current {
                    if palette.len() < limit && !palette.contains(&color) {
                        palette.push(color);
                    }
                }
            }
            let mut plan = PrintGradients::anycubic(
                plates,
                &colors,
                palette,
                purpose == ProjectWritePurpose::PrintExport,
            )?;
            let mut slots = plan.quantized.face_slots.as_mut_slice();
            for plate in plates {
                let (current, rest) = slots.split_at_mut(plate.mesh.faces.len());
                super::gradient::restore_matching_slots(
                    plate.mesh,
                    &plan.quantized.palette,
                    current,
                );
                if purpose == ProjectWritePurpose::EngineeringSave {
                    super::texture_mapping::restore_confirmed_slots(plate.mesh, profile, current);
                }
                slots = rest;
            }
            gradients = Some(plan);
        } else if let (Some(source), Some(palette)) = (source, source_palette) {
            preserve_source_slots = true;
            let native_definitions = source.native_definitions();
            native_definitions_len = native_definitions.len();
            let native_count = source.native_slot_count()?;
            let original_limit = palette.len() + native_count;
            let mut plan = PrintGradients::with_palette(
                plates,
                &colors,
                palette,
                native_definitions,
                native_count,
            );
            super::gradient::restore_original_slots(
                plates,
                original_limit,
                &mut plan.quantized.face_slots,
            );
            gradients = Some(plan);
        } else if purpose == ProjectWritePurpose::PrintExport
            && source.is_none()
            && has_gradient
        {
            if let Some(selection) = anycubic_selection {
                let resolved = selection
                    .resolve(0)
                    .map_err(|e| format!("export selection: {e}"))?;
                let limit = resolved
                    .machine
                    .filament_slot_count(&selection.nozzle_diameter);
                if let Some(palette) = PrintGradients::physical_palette(plates, limit) {
                    gradients = Some(PrintGradients::anycubic(plates, &colors, palette, true)?);
                }
            } else if let Some(selection) =
                selection.filter(|s| s.target_slicer == "snapmaker_orca")
            {
                let resolved = selection
                    .resolve(0)
                    .map_err(|e| format!("export selection: {e}"))?;
                let physical_limit = resolved.machine.extruder_count(&selection.nozzle_diameter);
                gradients = PrintGradients::build(plates, &colors, physical_limit);
            }
        }
        let quantized = if let Some(gradient) = &gradients {
            &gradient.quantized
        } else if let Some(source) = source {
            let physical = source.physical_palette()?;
            let keep_slots = purpose == ProjectWritePurpose::EngineeringSave
                && physical.len() <= usize::from(MAX_EXTRUDER_SLOT)
                && plates
                    .iter()
                    .any(|p| !p.mesh.source_material_slots.is_empty());
            let mut flat = source.quantize(&colors, colors.len(), keep_slots)?;
            if keep_slots {
                super::gradient::restore_original_slots(
                    plates,
                    physical.len(),
                    &mut flat.face_slots,
                );
                preserve_source_slots = flat.palette == physical;
            }
            quantized_project = flat;
            &quantized_project
        } else {
            if let Some(default) = &default_u1 {
                let machine = default.resolve(0)?.machine;
                let slots = machine.extruder_count(&default.nozzle_diameter);
                let mut flat = quantize_project(plates, &colors, slots);
                // U1 has four physical toolheads even for a single-colour plate.
                flat.palette.resize(slots, [200, 200, 200]);
                quantized_project = flat;
            } else {
                let limit = if anycubic_selection.is_some() {
                    ANYCUBIC_MAX_PHYSICAL_SLOTS + 1
                } else {
                    usize::from(MAX_EXTRUDER_SLOT)
                };
                quantized_project = quantize_project(plates, &colors, limit);
            }
            &quantized_project
        };
        resolved_project = if source.is_some() {
            None
        } else {
            selection
                .map(|s| s.resolve(quantized.palette.len()))
                .transpose()
                .map_err(|e| format!("export selection: {e}"))?
        };
        (quantized, resolved_project.as_ref())
    };
    let anycubic = resolved.filter(|sel| sel.target_slicer == ANYCUBIC_SLICER_NEXT);
    let anycubic_recipes = texture
        .map(|t| t.anycubic_recipes.as_slice())
        .or_else(|| gradients.as_ref().map(|g| g.anycubic_recipes.as_slice()))
        .unwrap_or_default();
    let project_config = if let Some(sel) =
        anycubic.filter(|_| restored_anycubic.is_none() && !anycubic_recipes.is_empty())
    {
        build_anycubic_mixed_settings(&quantized.palette, sel, anycubic_recipes)?
    } else {
        build_project_settings_config(&quantized.palette, resolved).into_bytes()
    };
    let omitted_gradient_recipes = gradients.as_ref().map_or(0, |g| g.omitted_recipes);
    if omitted_gradient_recipes > 0 && purpose == ProjectWritePurpose::PrintExport {
        return Err(format!(
            "Snapmaker Orca supports 64 total filament slots. Reduce the number of gradient recipes by at least {omitted_gradient_recipes}, or split the project."
        ));
    }
    let mut entries = vec![
        (PROJECT_CONFIG_PATH.to_string(), project_config),
        (
            "[Content_Types].xml".to_string(),
            build_content_types().into_bytes(),
        ),
        ("_rels/.rels".to_string(), build_rels().into_bytes()),
    ];
    match resolved {
        // Selected path: the machine + process presets are embedded so Orca's
        // dropdown can show the full vendor name ("Snapmaker U1 (0.4 nozzle)")
        // even when the vendor profile is not installed. Filament presets are
        // deliberately NOT embedded — the project file's N-length arrays carry
        // everything the spool card needs, and Orca itself writes zero
        // filament files for "stock filament, custom colours" (REFUTE-7).
        Some(sel) => {
            entries.push((
                MACHINE_PRESET_PATH.to_string(),
                build_selected_machine_config(sel).into_bytes(),
            ));
            entries.push((
                PROCESS_PRESET_PATH.to_string(),
                build_selected_process_config(sel).into_bytes(),
            ));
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
                entries.push((
                    filament_preset_path(slot),
                    if anycubic.is_some() {
                        build_anycubic_filament_config(f, &sel.variant.preset_name, *rgb)
                    } else {
                        build_selected_filament_config(f, slot, *rgb)
                    }
                    .into_bytes(),
                ));
            }
        }
        // Generic path: keep the original 1 + N layout (machine + process +
        // one filament preset per slot).
        None => {
            let machine_config = build_machine_profile_config();
            let process_config = build_process_profile_config();
            entries.push((MACHINE_PRESET_PATH.to_string(), machine_config.into_bytes()));
            entries.push((PROCESS_PRESET_PATH.to_string(), process_config.into_bytes()));
            for (i, rgb) in quantized.palette.iter().enumerate() {
                let slot = (i + 1) as u8;
                let slot_rgb = [rgb[0], rgb[1], rgb[2]];
                entries.push((
                    filament_preset_path(slot),
                    build_filament_profile_config(slot, slot_rgb).into_bytes(),
                ));
            }
        }
    }

    if let Some((source, _, original_palette)) = &restored_anycubic {
        source.apply_anycubic_recipes(
            original_palette,
            &quantized.palette,
            anycubic_recipes,
            &mut entries,
        )?;
    } else if let Some(source) = source {
        if preserve_source_slots {
            source.apply_unchanged(&mut entries)?;
        } else {
            source.apply(&quantized.palette, &mut entries)?;
        }
    }
    let config = entries
        .iter_mut()
        .find(|(path, _)| path == PROJECT_CONFIG_PATH)
        .unwrap();
    let mut settings: serde_json::Value =
        serde_json::from_slice(&config.1).map_err(|e| format!("project settings: {e}"))?;
    let definitions = texture
        .map(|t| t.definitions.as_str())
        .or_else(|| gradients.as_ref().map(|g| g.definitions.as_str()));
    if let Some(definitions) = definitions {
        if definitions.is_empty() {
            settings.as_object_mut().ok_or("Project settings are not an object")?
                .remove("mixed_filament_definitions");
        } else {
            settings["mixed_filament_definitions"] = definitions.into();
        }
    }
    let (mut bed_width, mut bed_depth) = crate::threemf::bed_size(&config.1);
    let bed_fallback = bed_width <= 0.0 || bed_depth <= 0.0;
    if bed_fallback {
        // The built-in generic profile uses a 220 mm square bed.
        bed_width = 220.0;
        bed_depth = 220.0;
        settings["printable_area"] = serde_json::json!(["0x0", "220x0", "220x220", "0x220"]);
    }
    if definitions.is_some() || bed_fallback {
        config.1 = serde_json::to_vec_pretty(&settings).map_err(|e| e.to_string())?;
    }
    if definitions.is_some_and(|d| d.len() > native_definitions_len) {
        let marker = GradientPrintMarker { version: 2, native_definitions_len };
        entries.push((
            GRADIENT_PRINT_PART.into(),
            serde_json::to_vec(&marker).map_err(|e| e.to_string())?,
        ));
    }
    let mut worlds = Vec::with_capacity(plates.len());
    let mut headers = Vec::with_capacity(plates.len());
    let mut review_placement = [0.; 3];
    for (i, plate) in plates.iter().enumerate() {
        let origin = crate::threemf::plate_origin(i as u32 + 1, plates.len(), bed_width, bed_depth);
        let placement = placement_offset(
            plate.mesh,
            bed_width,
            bed_depth,
            purpose,
            anycubic.and_then(|sel| sel.variant.bed_center),
        )?;
        let world: Vec<_> = plate
            .mesh
            .vertices
            .iter()
            .map(|v| {
                [
                    v[0] + placement[0] + origin[0],
                    v[1] + placement[1] + origin[1],
                    v[2] + placement[2],
                ]
            })
            .collect();
        if world.iter().flatten().any(|value| !value.is_finite()) {
            return Err("Model placement exceeds the supported numeric range".into());
        }
        let (history, history_truncated, history_kept) =
            project_state::encode_project_history(&plate.mesh.history);
        let (vertices, fingerprint) =
            if matches!(content, ProjectContent::Review) && placement != [0.; 3] {
                review_placement = placement;
                let raw = &plate.mesh.vertices;
                let local = project_state::fingerprint_of(raw, &plate.mesh.faces);
                entries.push((
                    project_state::REVIEW_LOCAL_GEOMETRY.into(),
                    serde_json::to_vec(&local).map_err(|error| error.to_string())?,
                ));
                (
                    raw.clone(),
                    project_state::translated_fingerprint(raw, &plate.mesh.faces, placement),
                )
            } else {
                let fingerprint = project_state::fingerprint_of(&world, &plate.mesh.faces);
                (world, fingerprint)
            };
        headers.push(project_state::PlateStateHeader {
            plater_id: i as u32 + 1,
            name: plate.name.clone(),
            object_ids: vec![i as u32 + 1],
            fingerprint,
            history_truncated,
            placement_offset: placement,
        });
        worlds.push(vertices);
        entries.push((
            format!("Metadata/cym/plate_{}.bin", i + 1),
            project_state::encode_plate_state(plate.mesh),
        ));
        entries.push((format!("Metadata/cym/history_{}.bin", i + 1), history));
        if let Some(entry) = crate::threemf::source_materials_entry(i, plate.mesh, fingerprint) {
            entries.push(entry);
        }
        if purpose == ProjectWritePurpose::EngineeringSave {
            use crate::threemf::paint_groups::{engineering_entry, label_stamp, GroupLayer};
            if GroupLayer::ALL.iter().any(|layer| layer.stored(plate.mesh).is_some())
                && plate.mesh.segment_labels.len() == plate.mesh.faces.len()
            {
                let stamp = label_stamp(&plate.mesh.segment_labels);
                for layer in GroupLayer::ALL {
                    if let Some(entry) = engineering_entry(i, plate.mesh, fingerprint, layer, stamp, history_kept)? {
                        entries.push(entry);
                    }
                }
            }
            if let Some(entry) =
                crate::threemf::assembly_hints::engineering_entry(i, plate.mesh, fingerprint)
            {
                entries.push(entry);
            }
        }
        if !plate.mesh.gradient_faces.is_empty() || !plate.mesh.gradient_ramps.is_empty() {
            entries.push((
                format!("Metadata/cym/gradient_faces_{}.bin", i + 1),
                project_state::encode_gradient_faces(plate.mesh),
            ));
        }
        if !plate.mesh.texture_painting && !plate.mesh.paint_sources.is_empty() {
            entries.push((
                format!("Metadata/cym/paint_sources_{}.bin", i + 1),
                project_state::encode_paint_sources(plate.mesh),
            ));
        }
        if plate.mesh.texture_painting
            || plate.mesh.tracks_projection_edits()
            || plate.mesh.texture_slot_mapping.is_some()
        {
            let mapping = texture
                .map(|snapshot| &snapshot.mapping)
                .or(plate.mesh.texture_slot_mapping.as_ref());
            entries.push((
                crate::engineering::texture_part_name(i),
                crate::engineering::encode_texture_part(plate.mesh, fingerprint, mapping)?,
            ));
        }
    }
    let state = project_state::ProjectState {
        unit: "millimeter".into(),
        active_plate: active_index as u32 + 1,
        paint_sources_complete: true,
        plates: headers,
    };
    let history_truncated = state
        .plates
        .iter()
        .map(|plate| plate.history_truncated)
        .collect();
    entries.push((
        ENGINEERING_HEADER_PATH.into(),
        project_state::encode_project_json(&state).into_bytes(),
    ));
    entries.push((
        MODEL_PATH.into(),
        build_project_model_xml(
            plates,
            &worlds,
            &quantized.face_slots,
            definitions.is_some_and(|d| !d.is_empty()),
            anycubic.is_some(),
            review_placement,
        )?.into_bytes(),
    ));
    entries.push((
        "Metadata/model_settings.config".into(),
        build_model_settings(
            plates,
            quantized.palette.len() + anycubic_recipes.len(),
            anycubic.is_some(),
            review_placement,
        )
        .into_bytes(),
    ));
    progress(0.7, "3mf:zip");
    let (file, temporary) = TemporaryOutput::create(output_path)?;
    let mut zip = zip::ZipWriter::new(file);
    let options = zip::write::SimpleFileOptions::default()
        .compression_method(zip::CompressionMethod::Deflated);
    for (path, body) in entries {
        zip.start_file(&path, options)
            .map_err(|e| format!("Failed to create {path} entry: {e}"))?;
        std::io::Write::write_all(&mut zip, &body)
            .map_err(|e| format!("Failed to write {path}: {e}"))?;
    }
    let file = zip
        .finish()
        .map_err(|e| format!("Failed to finalize ZIP: {e}"))?;
    file.sync_all()
        .map_err(|e| format!("Failed to sync ZIP: {e}"))?;
    drop(file);
    std::fs::rename(&temporary.path, output_path)
        .map_err(|e| format!("Failed to replace project: {e}"))?;
    progress(0.97, "3mf:zip");
    Ok(ProjectExportReport { history_truncated, omitted_gradient_recipes })
}

fn quantize_project(plates: &[ProjectPlate<'_>], colors: &[[u8; 4]], max_slots: usize) -> Quantized {
    let mut merged = std::collections::BTreeMap::new();
    for plate in plates {
        for (rgb, count) in ColorHistograms::flat_from_mesh(plate.mesh) {
            *merged.entry(rgb).or_insert(0usize) += count;
        }
    }
    let mut palette = quantize_histogram(
        &merged.into_iter().collect::<Vec<_>>(),
        max_slots,
    );
    if palette.is_empty() {
        palette.push([200, 200, 200]);
    }
    let face_slots = map_colors_to_palette(colors, &palette);
    Quantized {
        palette,
        face_slots,
    }
}

pub fn project_colors(plates: &[ProjectPlate<'_>]) -> Result<Vec<[u8; 4]>, String> {
    let mut colors = Vec::new();
    for plate in plates {
        let mesh = plate.mesh;
        if mesh.face_colors.is_empty() {
            colors.extend(std::iter::repeat([200, 200, 200, 255]).take(mesh.faces.len()));
        } else if mesh.face_colors.len() != mesh.faces.len() {
            return Err(format!(
                "Plate {} has inconsistent face colours",
                plate.name
            ));
        } else {
            colors.extend_from_slice(&mesh.face_colors);
        }
    }
    Ok(colors)
}

fn placement_offset(
    mesh: &MeshModel,
    width: f32,
    depth: f32,
    purpose: ProjectWritePurpose,
    bed_center: Option<[f64; 2]>,
) -> Result<[f32; 3], String> {
    if mesh.vertices.is_empty() {
        return Ok([0.0; 3]);
    }
    let mut min = [f32::INFINITY; 3];
    let mut max = [f32::NEG_INFINITY; 3];
    for v in &mesh.vertices {
        for i in 0..3 {
            if !v[i].is_finite() {
                return Err("Model contains non-finite coordinates".into());
            }
            min[i] = min[i].min(v[i]);
            max[i] = max[i].max(v[i]);
        }
    }
    if (0..3).any(|axis| !(max[axis] - min[axis]).is_finite()) {
        return Err("Model coordinate extent exceeds the supported numeric range".into());
    }
    if purpose == ProjectWritePurpose::PrintExport
        && (max[0] - min[0] > width || max[1] - min[1] > depth)
    {
        return Err("Model does not fit the selected print bed; choose a larger printer".into());
    }
    if let Some([x, y]) = bed_center {
        return Ok([
            (x - (f64::from(min[0]) + f64::from(max[0])) * 0.5) as f32,
            (y - (f64::from(min[1]) + f64::from(max[1])) * 0.5) as f32,
            -min[2],
        ]);
    }
    let mut shift = [0.0; 3];
    for (axis, size) in [(0, width), (1, depth)] {
        if min[axis] < 0.0 || max[axis] > size {
            shift[axis] = (size - (max[axis] - min[axis])) * 0.5 - min[axis];
        }
    }
    if min[2] < 0.0 {
        shift[2] = -min[2];
    }
    Ok(shift)
}

fn build_project_model_xml(
    plates: &[ProjectPlate<'_>],
    worlds: &[Vec<[f32; 3]>],
    slots: &[u8],
    has_native_slots: bool,
    anycubic: bool,
    review_placement: [f32; 3],
) -> Result<String, String> {
    use std::fmt::Write;
    let encode_slot = if has_native_slots || anycubic {
        encode_snapmaker_paint_color
    } else {
        encode_paint_color
    };
    let mut xml = format!(
        r#"<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xml:lang="en-US" xmlns="{NS_CORE}" xmlns:BambuStudio="{NS_BAMBU}">"#
    );
    if anycubic {
        xml.push_str(r#"<metadata name="Application">OrcaSlicer-2.2.0</metadata><metadata name="BambuStudio:3mfVersion">1</metadata>"#);
    }
    xml.push_str("<resources>");
    let mut offset = 0;
    for (i, plate) in plates.iter().enumerate() {
        write!(
            xml,
            r#"<object id="{}" type="model"><mesh><vertices>"#,
            i + 1
        )
        .unwrap();
        for v in &worlds[i] {
            write!(
                xml,
                r#"<vertex x="{:.6}" y="{:.6}" z="{:.6}"/>"#,
                v[0], v[1], v[2]
            )
            .unwrap();
        }
        xml.push_str("</vertices><triangles>");
        for face in &plate.mesh.faces {
            if face
                .iter()
                .any(|&v| v as usize >= plate.mesh.vertices.len())
            {
                return Err("Model contains an invalid face index".into());
            }
            let paint = encode_slot(slots[offset]).ok_or("Invalid extruder slot")?;
            offset += 1;
            write!(
                xml,
                r#"<triangle v1="{}" v2="{}" v3="{}" paint_color="{}"/>"#,
                face[0], face[1], face[2], paint
            )
            .unwrap();
        }
        xml.push_str("</triangles></mesh></object>");
    }
    xml.push_str("</resources><build>");
    for i in 0..plates.len() {
        write!(xml, r#"<item objectid="{}" printable="1""#, i + 1).unwrap();
        if review_placement != [0.; 3] {
            let [x, y, z] = review_placement.map(f64::from);
            write!(xml, r#" transform="1 0 0 0 1 0 0 0 1 {x} {y} {z}""#).unwrap();
        }
        xml.push_str("/>");
    }
    xml.push_str("</build></model>");
    Ok(xml)
}

fn build_model_settings(
    plates: &[ProjectPlate<'_>],
    slots: usize,
    anycubic: bool,
    review_placement: [f32; 3],
) -> String {
    use std::fmt::Write;
    let mut xml = String::from(r#"<?xml version="1.0" encoding="UTF-8"?><config>"#);
    for (i, plate) in plates.iter().enumerate() {
        let name = quick_xml::escape::escape(&plate.name);
        write!(xml,r#"<object id="{}"><metadata key="name" value="{}"/><metadata key="extruder" value="0"/><part id="{}" subtype="normal_part"><metadata key="name" value="{}"/></part></object>"#,i+1,name,i+1,name).unwrap();
    }
    let maps = vec!["1"; slots].join(" ");
    for (i, plate) in plates.iter().enumerate() {
        write!(
            xml,
            r#"<plate><metadata key="plater_id" value="{}"/>"#,
            i + 1
        )
        .unwrap();
        // Anycubic 2.0.0.7 renders custom plate labels using OpenGL even in
        // its CLI. Keep the name on the object and in CYM's plate state.
        if !anycubic {
            let name = quick_xml::escape::escape(&plate.name);
            write!(xml, r#"<metadata key="plater_name" value="{name}"/>"#).unwrap();
        }
        write!(xml,r#"<metadata key="locked" value="false"/><metadata key="filament_map_mode" value="Auto For Flush"/><metadata key="filament_maps" value="{}"/><model_instance><metadata key="object_id" value="{}"/><metadata key="instance_id" value="0"/><metadata key="identify_id" value="{}"/></model_instance></plate>"#,maps,i+1,i+1).unwrap();
    }
    xml.push_str("<assemble>");
    let [x, y, z] = review_placement.map(f64::from);
    for i in 0..plates.len() {
        write!(xml,r#"<assemble_item object_id="{}" instance_id="0" transform="1 0 0 0 1 0 0 0 1 {x} {y} {z}" offset="0 0 0"/>"#,i+1).unwrap();
    }
    xml.push_str("</assemble></config>");
    xml
}

/// Keep the original project intact until a complete ZIP has reached disk.
struct TemporaryOutput {
    path: std::path::PathBuf,
}

impl TemporaryOutput {
    fn create(output: &Path) -> Result<(std::fs::File, Self), String> {
        use std::sync::atomic::{AtomicU64, Ordering};
        static NEXT_ID: AtomicU64 = AtomicU64::new(0);
        let parent = output.parent().unwrap_or_else(|| Path::new("."));
        output.file_name().ok_or("Output path has no filename")?;
        loop {
            let path = parent.join(format!(
                ".cym-save-{}-{}.tmp",
                std::process::id(),
                NEXT_ID.fetch_add(1, Ordering::Relaxed)
            ));
            match std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&path)
            {
                Ok(file) => return Ok((file, Self { path })),
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(error) => return Err(format!("Failed to create temporary project: {error}")),
            }
        }
    }
}

impl Drop for TemporaryOutput {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.path);
    }
}

/// Build `3D/3dmodel.model`.
///
/// `face_slots` is parallel to `mesh.faces` and holds 1-based extruder slots.
/// Every face gets an explicit `paint_color`, including slot 1: leaving it off
/// would make the face inherit the volume's default extruder, and nothing in
/// this writer guarantees that default is 1.
fn build_model_xml(mesh: &MeshModel, face_slots: &[u8]) -> Result<String, String> {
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

/// Mirrors what `_add_content_types_file_to_archive` writes in `bbs_3mf.cpp`,
/// plus the two default types the engineering parts are declared under.
/// Note that `.config` is deliberately absent there too; the reader locates
/// `project_settings.config` by path, not by content type.
///
/// The engineering parts are declared by *extension* rather than per-part
/// `Override` entries: the reader is path-driven, and two defaults cover every
/// part under `Metadata/cym/` without restating each name.
fn build_content_types() -> String {
    r#"<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
 <Default Extension="png" ContentType="image/png"/>
 <Default Extension="gcode" ContentType="text/x.gcode"/>
 <Default Extension="bin" ContentType="application/octet-stream"/>
 <Default Extension="json" ContentType="application/json"/>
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
    use crate::mesh::history::OpKind;
    use crate::mesh::model::{MeshModel, MANUAL_SEGMENT_OFFSET};
    use std::collections::HashMap;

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

    fn model_xml_of(colors: Vec<[u8; 4]>) -> String {
        let mesh = two_face_mesh(colors);
        let quantized = quantize_face_colors(&mesh.face_colors, MAX_EXTRUDER_SLOT as usize);
        build_model_xml(&mesh, &quantized.face_slots).expect("model xml must build")
    }

    #[test]
    fn snapmaker_ratio_export_uses_physical_and_virtual_slots() {
        use crate::paint::gradient::GradientSample;

        let colors = [[255, 0, 0, 255], [255, 255, 0, 255], [0, 0, 255, 255]];
        let pairs = [(0, 1), (1, 2)];
        let mut mesh = MeshModel::new();
        for i in 0..=6 {
            let x = i as f32 * 6.0;
            mesh.vertices.extend([[x, 0., 0.], [x, 10., 0.], [x, 10., 20.], [x, 0., 20.]]);
        }
        for i in 0..6u32 {
            for edge in 0..4 {
                let left = i * 4 + edge;
                let next = i * 4 + (edge + 1) % 4;
                let start = mesh.faces.len() as u32;
                mesh.faces.extend([[left, next + 4, left + 4], [left, next, next + 4]]);
                if edge == 3 {
                    let (from, to) = pairs[i as usize / 3];
                    let mix = [16384, 32768, 49151][i as usize % 3];
                    for face in start..start + 2 {
                        mesh.gradient_faces.insert(face, GradientSample { from: colors[from], to: colors[to], mix, ramp_id: 0 });
                    }
                    let blended = crate::mesh::face_colors::mix_color(&colors[from], &colors[to], f32::from(mix) / f32::from(u16::MAX));
                    mesh.face_colors.extend([blended; 2]);
                } else {
                    mesh.face_colors.extend([[138, 138, 138, 255]; 2]);
                }
            }
        }
        mesh.faces.extend([[0, 2, 1], [0, 3, 2], [24, 25, 26], [24, 26, 27]]);
        mesh.face_colors.extend([[138, 138, 138, 255]; 4]);
        mesh.segment_labels.resize(mesh.faces.len(), 0);

        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("gradient.3mf");
        let mut selection = ExportSelection {
            machine_id: "snapmaker_u1".into(),
            nozzle_diameter: "0.4".into(),
            process_name: "0.20 Standard @Snapmaker U1 (0.4 nozzle)".into(),
            filament_names: vec![],
            target_slicer: "snapmaker_orca".into(),
        };
        export_3mf(&mesh, &path, Some(&selection), &|_, _| {}).unwrap();
        let mut package = crate::threemf::opc::Package::open(&path).unwrap();
        let cfg: serde_json::Value = serde_json::from_slice(&package.read(PROJECT_CONFIG_PATH).unwrap()).unwrap();
        assert_eq!(cfg["filament_colour"].as_array().unwrap().len(), 4);
        let definitions = cfg["mixed_filament_definitions"].as_str().unwrap();
        let rows = definitions.split(';').collect::<Vec<_>>();
        assert_eq!(rows.len(), 2, "one native gradient per adjacent filament pair");
        assert!(rows.iter().all(|row| row.contains(",m0,z2,") && row.contains(",cm3,r1/")));
        let model = String::from_utf8(package.read(MODEL_PATH).unwrap()).unwrap();
        for slot in 5..=6 {
            let tag = format!("paint_color=\"{}\"", encode_paint_color(slot).unwrap());
            assert_eq!(model.matches(&tag).count(), 6, "virtual slot {slot}");
        }
        if let Some(output) = std::env::var_os("CYM_GRADIENT_QA_3MF") {
            std::fs::copy(&path, output).unwrap();
        }

        let saved_path = dir.path().join("saved-gradient.3mf");
        let source = super::super::source_presets::SourcePresets::read(&path).unwrap().unwrap();
        mesh.face_colors[0] = [22, 19, 30, 255];
        write_project_3mf(
            &[ProjectPlate { name: "gradient".into(), mesh: &mesh }],
            0, &saved_path, None, Some(&source), ProjectWritePurpose::EngineeringSave,
            &|_, _| {},
        ).unwrap();
        let mut saved = crate::threemf::opc::Package::open(&saved_path).unwrap();
        let saved_cfg: serde_json::Value = serde_json::from_slice(&saved.read(PROJECT_CONFIG_PATH).unwrap()).unwrap();
        assert_eq!(saved_cfg["filament_colour"], cfg["filament_colour"]);
        assert_eq!(saved_cfg["mixed_filament_definitions"], cfg["mixed_filament_definitions"]);
        let saved_model = String::from_utf8(saved.read(MODEL_PATH).unwrap()).unwrap();
        for slot in 5..=6 {
            let tag = format!("paint_color=\"{}\"", encode_paint_color(slot).unwrap());
            assert_eq!(saved_model.matches(&tag).count(), 6, "save virtual slot {slot}");
        }
        mesh.face_colors[0] = [138, 138, 138, 255];

        selection.target_slicer = "orcaslicer".into();
        let flat_path = dir.path().join("flat.3mf");
        export_3mf(&mesh, &flat_path, Some(&selection), &|_, _| {}).unwrap();
        let mut package = crate::threemf::opc::Package::open(&flat_path).unwrap();
        let cfg: serde_json::Value = serde_json::from_slice(&package.read(PROJECT_CONFIG_PATH).unwrap()).unwrap();
        assert!(cfg.get("mixed_filament_definitions").is_none());
        assert_eq!(cfg["filament_colour"].as_array().unwrap().len(), 7);
    }

    #[test]
    fn native_gradient_slot_budget_protects_print_and_preserves_engineering_save() {
        use crate::paint::gradient::GradientSample;

        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("gradient.3mf");
        let selection = ExportSelection {
            machine_id: "snapmaker_u1".into(),
            nozzle_diameter: "0.4".into(),
            process_name: "0.20 Standard @Snapmaker U1 (0.4 nozzle)".into(),
            filament_names: vec![],
            target_slicer: "snapmaker_orca".into(),
        };
        let sample = GradientSample {
            from: [255, 0, 0, 255],
            to: [0, 0, 255, 255],
            mix: 32768,
            ramp_id: 0,
        };
        let mut mesh = MeshModel::new();
        for face in 0..63 {
            let x = face as f32 * 2.;
            mesh.vertices.extend([[x, 0., 0.], [x + 1., 0., 0.], [x, 0., 1.]]);
            mesh.faces.push([3 * face, 3 * face + 1, 3 * face + 2]);
            mesh.face_colors.push(sample.rgba());
            mesh.segment_labels.push(0);
            mesh.gradient_faces.insert(face, sample);
        }
        mesh.build_adjacency();
        // Two physical filaments leave room for exactly 62 disconnected recipes.
        mesh.gradient_faces.remove(&62);
        mesh.face_colors[62] = sample.from;
        export_3mf(&mesh, &path, Some(&selection), &|_, _| {}).unwrap();
        let original = std::fs::read(&path).unwrap();
        let presets = super::super::source_presets::SourcePresets::read(&path)
            .unwrap()
            .unwrap();

        mesh.gradient_faces.insert(62, sample);
        mesh.face_colors[62] = sample.rgba();
        let error = export_3mf(&mesh, &path, Some(&selection), &|_, _| {}).unwrap_err();
        assert!(error.contains("Reduce the number of gradient recipes by at least 1"), "{error}");
        assert_eq!(std::fs::read(&path).unwrap(), original);

        let report = write_project_3mf(
            &[ProjectPlate { name: "gradient".into(), mesh: &mesh }],
            0, &path, None, Some(&presets), ProjectWritePurpose::EngineeringSave, &|_, _| {},
        )
        .unwrap();
        assert_eq!(report.omitted_gradient_recipes, 1);
        let restored = crate::threemf::load_plate(&path, 0, &|_, _| {}).unwrap().mesh;
        assert_eq!(restored.gradient_faces, mesh.gradient_faces);
        assert_eq!(restored.face_colors, mesh.face_colors);
    }

    #[test]
    fn saving_gradient_over_an_imported_mixed_project_keeps_its_slot_dependent_settings() {
        use crate::paint::gradient::GradientSample;
        use std::io::Write;

        let dir = tempfile::TempDir::new().unwrap();
        let input = dir.path().join("native.3mf");
        let cfg = serde_json::json!({
            "filament_colour": ["#212721", "#BA0C2F", "#FFFFFF", "#00FFFF"],
            "additional_cooling_fan_speed": ["70", "70", "70", "70", "70"],
            "mixed_filament_definitions": "1,2,1,1,62,0,g,w,m2,z0,xa0,xb0,d0,o0,u1,cm0",
            "printable_area": ["0x0", "270x0", "270x270", "0x270"],
        });
        let mut zip = zip::ZipWriter::new(std::fs::File::create(&input).unwrap());
        zip.start_file(PROJECT_CONFIG_PATH, zip::write::SimpleFileOptions::default()).unwrap();
        zip.write_all(&serde_json::to_vec(&cfg).unwrap()).unwrap();
        zip.finish().unwrap();
        let source = super::super::source_presets::SourcePresets::read(&input).unwrap().unwrap();
        let sample = GradientSample {
            from: [186, 12, 47, 255],
            to: [0, 255, 255, 255],
            mix: 32768,
            ramp_id: 0,
        };
        let imported_mix = [128, 22, 42, 255];
        let mut mesh = two_face_mesh(vec![sample.rgba(), imported_mix]);
        mesh.segment_labels = vec![0; 2];
        mesh.source_material_colors = vec![
            Some([33, 39, 33, 255]),
            Some([186, 12, 47, 255]),
            Some([255, 255, 255, 255]),
            Some([0, 255, 255, 255]),
            Some(imported_mix),
        ];
        mesh.source_material_slots = vec![1, 5];
        mesh.gradient_faces.insert(0, sample);
        let output = dir.path().join("saved.3mf");
        write_project_3mf(
            &[ProjectPlate { name: "gradient".into(), mesh: &mesh }],
            0, &output, None, Some(&source), ProjectWritePurpose::EngineeringSave,
            &|_, _| {},
        ).unwrap();
        let mut saved = crate::threemf::opc::Package::open(&output).unwrap();
        let project: serde_json::Value = serde_json::from_slice(&saved.read(PROJECT_CONFIG_PATH).unwrap()).unwrap();
        let existing = cfg["mixed_filament_definitions"].as_str().unwrap();
        let definitions = project["mixed_filament_definitions"].as_str().unwrap();
        assert_eq!(
            definitions.strip_prefix(existing),
            Some(";2,4,1,1,50,0,g,w,m0,z2,xa0,xb0,d0,o0,u2,cm3,r1/0.5300/0.4700")
        );
        assert_eq!(project["filament_colour"], cfg["filament_colour"]);
        assert_eq!(project["additional_cooling_fan_speed"], cfg["additional_cooling_fan_speed"]);
        let model = String::from_utf8(saved.read(MODEL_PATH).unwrap()).unwrap();
        for slot in [5, 6] {
            let tag = format!("paint_color=\"{}\"", encode_paint_color(slot).unwrap());
            assert_eq!(model.matches(&tag).count(), 1, "slot {slot}");
        }
        let plate = crate::threemf::load_plate(&output, 0, &|_, _| {}).unwrap();
        assert_eq!(plate.mesh.face_colors, mesh.face_colors);
        assert_eq!(plate.mesh.gradient_faces, mesh.gradient_faces);
        assert_eq!(plate.mesh.source_material_slots, mesh.source_material_slots);

        // Clearing the last gradient should not make the same source settings unsavable.
        mesh.gradient_faces.clear();
        let source = super::super::source_presets::SourcePresets::read(&output).unwrap().unwrap();
        let second_save = dir.path().join("saved-after-clearing.3mf");
        write_project_3mf(
            &[ProjectPlate { name: "solid".into(), mesh: &mesh }],
            0, &second_save, None, Some(&source), ProjectWritePurpose::EngineeringSave,
            &|_, _| {},
        ).unwrap();
        let mut saved = crate::threemf::opc::Package::open(&second_save).unwrap();
        let project: serde_json::Value = serde_json::from_slice(&saved.read(PROJECT_CONFIG_PATH).unwrap()).unwrap();
        assert_eq!(project, cfg);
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
        let xml = build_model_xml(&mesh, &quantized.face_slots).unwrap();
        let first = xml.find("v1=\"0\"").expect("face 0 must be present");
        let second = xml.find("v1=\"1\"").expect("face 1 must be present");
        assert!(
            first < second,
            "the reader indexes segmentation by triangle position, so face order is load bearing"
        );
    }

    #[test]
    fn an_interrupted_save_preserves_the_existing_project_and_cleans_temporary_files() {
        let dir = std::env::temp_dir().join(format!("cym-atomic-save-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("original.3mf");
        let previous = b"the user's existing project";
        std::fs::write(&path, previous).unwrap();
        let mesh = two_face_mesh(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            export_3mf(&mesh, &path, None, &|_, stage| {
                if stage == "3mf:zip" {
                    panic!("interrupted while writing ZIP");
                }
            })
        }));
        assert!(result.is_err());
        assert_eq!(std::fs::read(&path).unwrap(), previous);
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 1);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_failed_replacement_preserves_the_destination_and_removes_the_temporary_zip() {
        let dir = std::env::temp_dir().join(format!("cym-atomic-error-{}", std::process::id()));
        let path = dir.join("original.3mf");
        std::fs::create_dir_all(&path).unwrap();
        std::fs::write(path.join("sentinel"), b"keep").unwrap();
        let mesh = two_face_mesh(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        assert!(export_3mf(&mesh, &path, None, &|_, _| {}).is_err());
        assert_eq!(std::fs::read(path.join("sentinel")).unwrap(), b"keep");
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 1);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_long_valid_project_filename_can_still_be_saved() {
        let dir = std::env::temp_dir().join(format!("cym-atomic-long-name-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join(format!("{}.3mf", "x".repeat(245)));
        std::fs::write(&path, b"previous project").unwrap();
        let mesh = two_face_mesh(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        export_3mf(&mesh, &path, None, &|_, _| {}).unwrap();
        assert!(crate::threemf::read_project(&path, &|_, _| {}).is_ok());
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 1);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_successful_save_replaces_the_existing_project_with_a_readable_zip() {
        let dir = std::env::temp_dir().join(format!("cym-atomic-success-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("original.3mf");
        std::fs::write(&path, b"previous project").unwrap();
        let mesh = two_face_mesh(vec![[255, 0, 0, 255], [0, 0, 255, 255]]);
        export_3mf(&mesh, &path, None, &|_, _| {}).unwrap();
        let imported = crate::threemf::read_project(&path, &|_, _| {}).unwrap();
        assert_eq!(imported.plates[0].mesh.face_colors, mesh.face_colors);
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 1);
        std::fs::remove_dir_all(dir).unwrap();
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
        assert_eq!(
            filament["filament_settings_id"],
            serde_json::json!(["Generic PLA"])
        );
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

    // -----------------------------------------------------------------------
    // Engineering parts (`Metadata/cym/*`)
    // -----------------------------------------------------------------------

    /// A four-face tetrahedron with every piece of engineering state set to a
    /// non-default value: a hand-drawn region with a Chinese name, a second
    /// named region, an exact RGBA the quantiser would change, and one paint
    /// operation in history.
    ///
    /// `history` records the state *before* the paint, which is why undo must
    /// take face 1 back to the neutral grey while the other faces keep theirs.
    fn painted_mesh() -> MeshModel {
        let mut mesh = MeshModel::new();
        mesh.vertices = vec![
            [0.0, 0.0, 0.0],
            [20.0, 0.0, 0.0],
            [0.0, 20.0, 0.0],
            [0.0, 0.0, 20.0],
        ];
        mesh.faces = vec![[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]];

        const GREY: [u8; 4] = [138, 138, 138, 255];
        mesh.face_colors = vec![
            GREY,
            [12, 200, 30, 128],
            [0, 0, 255, 255],
            [255, 255, 0, 255],
        ];
        mesh.segment_labels = vec![0, MANUAL_SEGMENT_OFFSET + 1, 0, MANUAL_SEGMENT_OFFSET];
        mesh.next_manual_label = MANUAL_SEGMENT_OFFSET + 2;
        mesh.segment_names = HashMap::from([
            (MANUAL_SEGMENT_OFFSET, "左臂".to_string()),
            (MANUAL_SEGMENT_OFFSET + 1, "right arm".to_string()),
        ]);
        // `record` takes the values from before the write: the paint applied to
        // face 1 is already reflected in `face_colors` above.
        mesh.history
            .record(OpKind::Paint, Some(7), &[(1, GREY)], &[]);
        mesh
    }

    /// Export to a unique path under the shared temp directory.
    fn exported(mesh: &MeshModel, name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join("cym-3mf-test");
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join(name);
        export_3mf(mesh, &path, None, &|_, _| {}).expect("export must succeed");
        path
    }

    fn read_entry(archive: &mut zip::ZipArchive<std::fs::File>, name: &str) -> Vec<u8> {
        let mut body = Vec::new();
        std::io::Read::read_to_end(
            &mut archive
                .by_name(name)
                .unwrap_or_else(|_| panic!("{name} is missing")),
            &mut body,
        )
        .unwrap();
        body
    }

    /// The writer emits every component with `{:.6}`, so a round trip can only
    /// promise the values the file actually carries.
    fn canonical(vertices: &[[f32; 3]]) -> Vec<[f32; 3]> {
        vertices
            .iter()
            .map(|vertex| {
                vertex.map(|component| {
                    format!("{:.6}", component)
                        .parse::<f32>()
                        .expect("every f32 formats to a parsable string")
                })
            })
            .collect()
    }

    #[test]
    fn an_export_carries_the_engineering_parts_and_declares_their_content_types() {
        let mesh = painted_mesh();
        let path = exported(&mesh, "engineering-parts.3mf");

        let file = std::fs::File::open(&path).unwrap();
        let mut archive = zip::ZipArchive::new(file).expect("output must be a valid zip");
        let names: Vec<String> = archive.file_names().map(str::to_string).collect();
        for expected in [
            "Metadata/cym/project.json",
            "Metadata/cym/plate_1.bin",
            "Metadata/cym/history_1.bin",
        ] {
            assert!(
                names.iter().any(|name| name == expected),
                "{expected} is missing from the archive"
            );
        }

        let content_types =
            String::from_utf8(read_entry(&mut archive, "[Content_Types].xml")).unwrap();
        assert!(
            content_types
                .contains(r#"<Default Extension="bin" ContentType="application/octet-stream"/>"#),
            "the bin parts need a content type: {content_types}"
        );
        assert!(
            content_types.contains(r#"<Default Extension="json" ContentType="application/json"/>"#),
            "the json part needs a content type: {content_types}"
        );

        // The header must carry the unit and the fingerprint of the geometry
        // that was actually written.
        let json =
            String::from_utf8(read_entry(&mut archive, "Metadata/cym/project.json")).unwrap();
        let header = crate::export::project_state::decode_project_json(&json)
            .expect("the engineering header must parse");
        assert_eq!(header.unit, mesh.unit);
        assert_eq!(header.active_plate, 1);
        assert_eq!(header.plates.len(), 1);
        assert_eq!(header.plates[0].plater_id, 1);
        assert_eq!(
            header.plates[0].fingerprint,
            crate::export::project_state::fingerprint_of(&mesh.vertices, &mesh.faces),
            "the header must fingerprint the coordinates the writer emitted"
        );

        // Both binary parts must decode against the geometry in the same file.
        let plate_bytes = read_entry(&mut archive, "Metadata/cym/plate_1.bin");
        let state =
            crate::export::project_state::decode_plate_state(&plate_bytes, mesh.faces.len())
                .expect("plate_1.bin must parse");
        assert_eq!(state.face_colors, mesh.face_colors);
        assert_eq!(state.segment_labels, mesh.segment_labels);
        assert_eq!(state.next_manual_label, mesh.next_manual_label);
        assert_eq!(state.segment_names, mesh.segment_names);

        let history_bytes = read_entry(&mut archive, "Metadata/cym/history_1.bin");
        let history =
            crate::export::project_state::decode_history(&history_bytes, mesh.faces.len())
                .expect("history_1.bin must parse")
                .expect("a known history must decode");
        assert_eq!(history.undo_depth(), mesh.history.undo_depth());
        assert_eq!(history.redo_depth(), mesh.history.redo_depth());

        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn a_saved_history_loss_notice_survives_reopening_and_saving_again() {
        let mut mesh = painted_mesh();
        mesh.history.set_persisted_truncated(true);
        let path = exported(&mesh, "engineering-truncated-history.3mf");
        let first = crate::threemf::read_project(&path, &|_, _| {}).unwrap();
        assert!(first.plates[0].history_dropped);
        assert!(first.plates[0].mesh.history.can_undo());
        export_3mf(&first.plates[0].mesh, &path, None, &|_, _| {}).unwrap();
        let second = crate::threemf::read_project(&path, &|_, _| {}).unwrap();
        assert!(second.plates[0].history_dropped);
        assert!(second.plates[0].mesh.history.can_undo());
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn export_then_read_restores_geometry_colours_labels_names_and_history() {
        let mesh = painted_mesh();
        let path = exported(&mesh, "engineering-roundtrip.3mf");

        let mut project =
            crate::threemf::read_project(&path, &|_, _| {}).expect("the export must read back");
        assert_eq!(project.plates.len(), 1, "P0 writes exactly one plate");
        assert_eq!(project.unit, "millimeter");
        let plate = &mut project.plates[0];
        assert_eq!(
            plate.engineering_state,
            crate::threemf::EngineeringState::Restored,
            "a file this build wrote must restore its engineering state"
        );
        assert_eq!(plate.plater_id, 1);

        assert_eq!(plate.mesh.faces, mesh.faces, "face order is the contract");
        assert_eq!(
            plate.mesh.vertices,
            canonical(&mesh.vertices),
            "geometry must survive the writer's {{:.6}} precision"
        );

        // The engineering state is authoritative, not the quantised palette:
        // alpha 128 survives even though the 3MF colour channel carries slots.
        assert_eq!(
            plate.mesh.face_colors, mesh.face_colors,
            "exact RGBA must come back, not the quantised palette"
        );
        assert_eq!(plate.mesh.segment_labels, mesh.segment_labels);
        assert_eq!(plate.mesh.segment_names, mesh.segment_names);
        assert_eq!(plate.mesh.next_manual_label, mesh.next_manual_label);

        // A restored history must be usable, not merely present.
        assert!(
            plate.mesh.history.can_undo(),
            "the saved paint operation must be undoable"
        );
        let mut colors = plate.mesh.face_colors.clone();
        let mut labels = plate.mesh.segment_labels.clone();
        assert!(
            plate.mesh.history.undo(&mut colors, &mut labels).is_some(),
            "one undo is available"
        );
        assert_eq!(
            colors,
            vec![
                [138, 138, 138, 255],
                [138, 138, 138, 255],
                [0, 0, 255, 255],
                [255, 255, 0, 255],
            ],
            "undo must revert only face 1, to the colour it had before the saved paint"
        );

        let _ = std::fs::remove_file(&path);
    }

    /// Pins the builder review's finding: a coordinate with more than six
    /// decimals changes its f32 bit pattern through `{:.6}`, so a writer that
    /// hashes raw bits would write a fingerprint the reader can never match —
    /// and the whole engineering state would be silently dropped on reopen.
    #[test]
    fn the_fingerprint_survives_the_writer_precision_round_trip() {
        let mut mesh = painted_mesh();
        mesh.vertices[0] = [0.123456789_f32, -1.23456789, 2.3456789];
        assert_ne!(
            format!("{:.6}", mesh.vertices[0][0])
                .parse::<f32>()
                .unwrap()
                .to_bits(),
            mesh.vertices[0][0].to_bits(),
            "precondition: this coordinate must actually lose bits through {{:.6}}"
        );

        let path = exported(&mesh, "engineering-precision.3mf");
        let project =
            crate::threemf::read_project(&path, &|_, _| {}).expect("the export must read back");
        let plate = &project.plates[0];
        assert_eq!(
            plate.engineering_state,
            crate::threemf::EngineeringState::Restored,
            "a high-precision coordinate must not make the reader drop the state"
        );
        let expected = canonical(&mesh.vertices);
        let shift =
            placement_offset(&mesh, 220.0, 220.0, ProjectWritePurpose::PrintExport, None).unwrap();
        let world_scale = mesh
            .vertices
            .iter()
            .flat_map(|vertex| (0..3).map(move |axis| (vertex[axis] + shift[axis]).abs()))
            .fold(1.0f32, f32::max);
        // Six decimal XML quantisation plus two f32 add/subtract roundings.
        let tolerance = 1e-6 + 2.0 * f32::EPSILON * world_scale;
        assert!(plate
            .mesh
            .vertices
            .iter()
            .zip(&expected)
            .all(|(a, b)| (0..3).all(|axis| (a[axis] - b[axis]).abs() <= tolerance)));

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

#[cfg(test)]
mod multi_plate_tests {
    use super::*;
    use crate::mesh::history::OpKind;
    fn triangle(color: [u8; 4]) -> MeshModel {
        let mut m = MeshModel::new();
        m.vertices = vec![[30.0, 30.0, 0.0], [40.0, 30.0, 0.0], [30.0, 40.0, 0.0]];
        m.faces = vec![[0, 1, 2]];
        m.face_colors = vec![color];
        m.segment_labels = vec![100001];
        m.segment_names.insert(100001, "精确区域".into());
        m.next_manual_label = 100002;
        m.history
            .record(OpKind::Paint, None, &[(0, [8, 9, 10, 255])], &[]);
        m
    }
    #[test]
    fn blended_stroke_source_survives_a_project_round_trip() {
        let mut mesh = triangle([170, 140, 190, 255]);
        let purple = [110, 45, 145, 255];
        mesh.record_paint_sources(Some(purple), &[(0, mesh.face_colors[0])]);
        let path =
            std::env::temp_dir().join(format!("cym-stroke-source-{}.3mf", std::process::id()));
        let plates = [ProjectPlate {
            name: "Stroke".into(),
            mesh: &mesh,
        }];
        export_project_3mf(&plates, 0, &path, None, None, &|_, _| {}).unwrap();
        let loaded = crate::threemf::load_plate(&path, 0, &|_, _| {})
            .unwrap()
            .mesh;
        std::fs::remove_file(path).unwrap();
        assert_eq!(loaded.face_colors, mesh.face_colors);
        assert_eq!(loaded.paint_source_groups(), vec![(purple, 1)]);
        assert_eq!(loaded.used_colors()[0].color, purple);
    }

    fn anycubic_s1() -> ExportSelection {
        ExportSelection {
            machine_id: "anycubic_kobra_s1".into(),
            nozzle_diameter: "0.4".into(),
            process_name: "0.20mm Standard @Anycubic Kobra S1 0.4 nozzle".into(),
            filament_names: vec![],
            target_slicer: "anycubic_slicer_next".into(),
        }
    }

    #[test]
    fn anycubic_multiplate_project_keeps_editable_gradients_and_native_paint() {
        let red = [255, 0, 0, 255];
        let blue = [0, 0, 255, 255];
        let mut first = triangle([128, 0, 127, 255]);
        let mut second = triangle(blue);
        second.source_material_slots = vec![2];
        second.source_material_colors = vec![Some(red), Some(blue)];
        let sample = crate::paint::gradient::GradientSample {
            from: red,
            to: blue,
            mix: 32768,
            ramp_id: 0,
        };
        first.face_colors[0] = sample.rgba();
        first.gradient_faces.insert(0, sample);
        let plates = [
            ProjectPlate {
                name: "Gradient".into(),
                mesh: &first,
            },
            ProjectPlate {
                name: "Solid".into(),
                mesh: &second,
            },
        ];
        let selection = anycubic_s1();
        let path =
            std::env::temp_dir().join(format!("cym-anycubic-multi-{}.3mf", std::process::id()));
        export_project_3mf(&plates, 1, &path, Some(&selection), None, &|_, _| {}).unwrap();
        let mut package = crate::threemf::opc::Package::open_with_limit(&path, 1_000_000).unwrap();
        let model = String::from_utf8(package.read(MODEL_PATH).unwrap()).unwrap();
        let settings: serde_json::Value =
            serde_json::from_slice(&package.read(PROJECT_CONFIG_PATH).unwrap()).unwrap();
        drop(package);
        assert!(model.contains(r#"name="Application">OrcaSlicer-2.2.0</metadata>"#));
        assert!(model.contains(r#"paint_color="0C""#));
        assert_eq!(
            settings["filament_mixed_components"],
            serde_json::json!(["", "", "2,1"])
        );
        assert_eq!(
            settings["filament_is_mixed"],
            serde_json::json!(["0", "0", "1"])
        );
        let index = crate::threemf::load_plates(&path).unwrap();
        assert_eq!(index.active_index, 1);
        assert_eq!(index.plates.len(), 2);
        let loaded = crate::threemf::load_plate(&path, 0, &|_, _| {}).unwrap();
        assert_eq!(loaded.mesh.face_colors, first.face_colors);
        assert_eq!(loaded.mesh.gradient_faces.get(&0).unwrap().mix, 32768);
        let mut input = crate::threemf::opc::Package::open_with_limit(&path, 1_000_000).unwrap();
        let mut custom = settings.clone();
        custom["travel_speed"] = "211".into();
        custom["nozzle_temperature"] = serde_json::json!(["203", "209", "217"]);
        let parts: Vec<_> = input
            .part_names()
            .iter()
            .map(|name| {
                let bytes = if name == PROJECT_CONFIG_PATH {
                    serde_json::to_vec(&custom).unwrap()
                } else {
                    input.read(name).unwrap()
                };
                (name.clone(), bytes)
            })
            .collect();
        drop(input);
        crate::threemf::test_support::write_3mf(
            &path,
            &parts
                .iter()
                .map(|(name, bytes)| (name.as_str(), bytes.clone()))
                .collect::<Vec<_>>(),
        );

        let restored = crate::threemf::read_project(&path, &|_, _| {}).unwrap();
        let source = crate::export::source_presets::SourcePresets::read(&path).unwrap();
        let plates: Vec<_> = restored
            .plates
            .iter()
            .map(|plate| ProjectPlate {
                name: plate.name.clone(),
                mesh: &plate.mesh,
            })
            .collect();
        write_project_3mf(
            &plates,
            1,
            &path,
            None,
            source.as_ref(),
            ProjectWritePurpose::EngineeringSave,
            &|_, _| {},
        )
        .unwrap();
        let mut package = crate::threemf::opc::Package::open_with_limit(&path, 1_000_000).unwrap();
        let saved: serde_json::Value =
            serde_json::from_slice(&package.read(PROJECT_CONFIG_PATH).unwrap()).unwrap();
        assert_eq!(saved["filament_colour"], settings["filament_colour"]);
        assert_eq!(
            saved["filament_mixed_components"],
            settings["filament_mixed_components"]
        );
        assert_eq!(
            saved["printer_settings_id"],
            settings["printer_settings_id"]
        );
        assert_eq!(saved["travel_speed"], custom["travel_speed"]);
        assert_eq!(saved["nozzle_temperature"], custom["nozzle_temperature"]);
        assert_eq!(
            String::from_utf8(package.read(MODEL_PATH).unwrap()).unwrap(),
            model,
            "Save must keep blue in slot one even though its original source used slot two"
        );
        drop(package);
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn saving_new_solid_paint_adds_an_anycubic_spool() {
        let red = [255, 0, 0, 255];
        let blue = [0, 0, 255, 255];
        let mesh = triangle(red);
        let path =
            std::env::temp_dir().join(format!("cym-anycubic-solid-{}.3mf", std::process::id()));
        export_3mf(&mesh, &path, Some(&anycubic_s1()), &|_, _| {}).unwrap();

        let source = crate::export::source_presets::SourcePresets::read(&path).unwrap();
        let mut plate = crate::threemf::load_plate(&path, 0, &|_, _| {}).unwrap();
        plate.mesh.face_colors[0] = blue;
        let plates = [ProjectPlate {
            name: plate.name,
            mesh: &plate.mesh,
        }];
        write_project_3mf(
            &plates,
            0,
            &path,
            None,
            source.as_ref(),
            ProjectWritePurpose::EngineeringSave,
            &|_, _| {},
        )
        .unwrap();

        let mut package = crate::threemf::opc::Package::open_with_limit(&path, 1_000_000).unwrap();
        let settings: serde_json::Value =
            serde_json::from_slice(&package.read(PROJECT_CONFIG_PATH).unwrap()).unwrap();
        assert_eq!(
            settings["filament_colour"],
            serde_json::json!(["#FF0000", "#0000FF"])
        );
        assert_eq!(
            settings["filament_settings_id"][0],
            settings["filament_settings_id"][1]
        );
        assert!(package.read(&filament_preset_path(2)).is_ok());
        let model = String::from_utf8(package.read(MODEL_PATH).unwrap()).unwrap();
        assert!(model.contains(r#"paint_color="8""#));
        drop(package);
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn all_plates_names_active_exact_colours_labels_and_history_round_trip() {
        let models = [
            triangle([255, 0, 0, 255]),
            triangle([0, 255, 0, 123]),
            triangle([0, 0, 255, 255]),
        ];
        let plates: Vec<_> = models
            .iter()
            .enumerate()
            .map(|(i, m)| ProjectPlate {
                name: format!("盘 {i}").into(),
                mesh: m,
            })
            .collect();
        let path =
            std::env::temp_dir().join(format!("cym-multi-roundtrip-{}.3mf", std::process::id()));
        export_project_3mf(&plates, 2, &path, None, None, &|_, _| {}).unwrap();
        let index = crate::threemf::load_plates(&path).unwrap();
        assert_eq!(index.active_index, 2);
        assert_eq!(index.plates.len(), 3);
        for (i, m) in models.iter().enumerate() {
            let mut p = crate::threemf::load_plate(&path, i, &|_, _| {}).unwrap();
            assert_eq!(p.name, format!("盘 {i}"));
            assert_eq!(
                p.engineering_state,
                crate::threemf::EngineeringState::Restored
            );
            assert_eq!(p.mesh.face_colors, m.face_colors);
            assert_eq!(p.mesh.segment_labels, m.segment_labels);
            assert_eq!(p.mesh.segment_names, m.segment_names);
            assert!(p.mesh.history.can_undo());
            p.mesh
                .history
                .undo(&mut p.mesh.face_colors, &mut p.mesh.segment_labels);
            assert_eq!(p.mesh.face_colors[0], [8, 9, 10, 255]);
        }
        std::fs::remove_file(path).unwrap();
    }
    #[test]
    fn negative_stl_is_placed_on_its_plate_and_restores_edit_coordinates() {
        let mut m = triangle([23, 45, 67, 255]);
        for p in &mut m.vertices {
            p[0] -= 35.0;
            p[1] -= 35.0;
        }
        let path =
            std::env::temp_dir().join(format!("cym-negative-roundtrip-{}.3mf", std::process::id()));
        export_project_3mf(
            &[ProjectPlate {
                name: "Centered".into(),
                mesh: &m,
            }],
            0,
            &path,
            None,
            None,
            &|_, _| {},
        )
        .unwrap();
        let p = crate::threemf::load_plate(&path, 0, &|_, _| {}).unwrap();
        assert_eq!(p.mesh.vertices, m.vertices);
        assert_eq!(
            p.engineering_state,
            crate::threemf::EngineeringState::Restored
        );
        std::fs::remove_file(path).unwrap();
    }
}

#[cfg(test)]
mod project_boundaries {
    use super::*;
    fn mesh() -> MeshModel {
        let mut m = MeshModel::new();
        m.vertices = vec![[30.0, 30.0, 0.0], [40.0, 30.0, 0.0], [30.0, 40.0, 0.0]];
        m.faces = vec![[0, 1, 2]];
        m.face_colors = vec![[1, 2, 3, 255]];
        m.segment_labels = vec![0];
        m
    }
    #[test]
    fn engineering_save_rejects_coordinate_extent_overflow_without_touching_output() {
        let mut m = mesh();
        m.vertices[0][0] = -3.0e38;
        m.vertices[1][0] = 3.0e38;
        let path =
            std::env::temp_dir().join(format!("cym-overflow-save-{}.3mf", std::process::id()));
        std::fs::write(&path, b"existing project").unwrap();
        let result = write_project_3mf(
            &[ProjectPlate {
                name: "Out of range".into(),
                mesh: &m,
            }],
            0,
            &path,
            None,
            None,
            ProjectWritePurpose::EngineeringSave,
            &|_, _| {},
        );
        assert!(
            result.is_err(),
            "finite inputs must not generate infinite saved geometry"
        );
        assert_eq!(std::fs::read(&path).unwrap(), b"existing project");
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn an_oversize_plate_does_not_damage_an_existing_project() {
        let mut m = mesh();
        m.vertices[1][0] = 300.0;
        let path =
            std::env::temp_dir().join(format!("cym-oversize-project-{}.3mf", std::process::id()));
        std::fs::write(&path, b"existing project").unwrap();
        assert!(export_project_3mf(
            &[ProjectPlate {
                name: "Too large".into(),
                mesh: &m
            }],
            0,
            &path,
            None,
            None,
            &|_, _| {}
        )
        .unwrap_err()
        .contains("does not fit"));
        assert_eq!(std::fs::read(&path).unwrap(), b"existing project");
        std::fs::remove_file(path).unwrap();
    }
    #[test]
    fn an_empty_plate_survives_next_to_a_coloured_plate() {
        let blank = MeshModel::new();
        let m = mesh();
        let path =
            std::env::temp_dir().join(format!("cym-empty-project-{}.3mf", std::process::id()));
        export_project_3mf(
            &[
                ProjectPlate {
                    name: "空盘".into(),
                    mesh: &blank,
                },
                ProjectPlate {
                    name: "Paint".into(),
                    mesh: &m,
                },
            ],
            0,
            &path,
            None,
            None,
            &|_, _| {},
        )
        .unwrap();
        let project = crate::threemf::read_project(&path, &|_, _| {}).unwrap();
        assert_eq!(project.plates.len(), 2);
        assert_eq!(project.plates[0].mesh.faces.len(), 0);
        assert_eq!(project.plates[1].mesh.face_colors, m.face_colors);
        std::fs::remove_file(path).unwrap();
    }
    #[test]
    #[ignore = "needs CYM_REAL_3MF_MULTI"]
    fn real_two_plate_project_export_preserves_every_plate_colour_and_identity() {
        let input = std::env::var("CYM_REAL_3MF_MULTI").unwrap();
        let original = crate::threemf::read_project(Path::new(&input), &|_, _| {}).unwrap();
        let source = super::super::source_presets::SourcePresets::read(Path::new(&input)).unwrap();
        let plates: Vec<_> = original
            .plates
            .iter()
            .map(|p| ProjectPlate {
                name: p.name.clone(),
                mesh: &p.mesh,
            })
            .collect();
        let path =
            std::env::temp_dir().join(format!("cym-real-multi-project-{}.3mf", std::process::id()));
        export_project_3mf(&plates, 1, &path, None, source.as_ref(), &|_, _| {}).unwrap();
        let index = crate::threemf::load_plates(&path).unwrap();
        assert_eq!(index.plates.len(), original.plates.len());
        assert_eq!(index.active_index, 1);
        for (i, old) in original.plates.iter().enumerate() {
            let p = crate::threemf::load_plate(&path, i, &|_, _| {}).unwrap();
            assert_eq!(
                p.engineering_state,
                crate::threemf::EngineeringState::Restored
            );
            assert_eq!(p.mesh.face_colors, old.mesh.face_colors);
            assert_eq!(p.mesh.faces.len(), old.mesh.faces.len());
            assert_eq!(p.name, old.name);
        }
        std::fs::remove_file(path).unwrap();
    }
}

#[cfg(test)]
mod histogram_palette_contract {
    use super::*;
    #[test]
    fn writing_uses_the_same_bounded_histogram_palette_as_preview() {
        let mut mesh = MeshModel::new();
        mesh.face_colors = (0..5000u32)
            .map(|i| [(i % 256) as u8, (i / 256) as u8, 31, 255])
            .collect();
        mesh.faces = vec![[0, 0, 0]; mesh.face_colors.len()];
        let plates = [ProjectPlate {
            name: "Many colours".into(),
            mesh: &mesh,
        }];
        let expected = super::super::quantize::quantize_histogram(
            &super::super::quantize::bounded_color_histogram(&mesh.face_colors, mesh.faces.len()),
            16,
        );
        assert_eq!(
            quantize_project(&plates, &mesh.face_colors, MAX_EXTRUDER_SLOT as usize).palette,
            expected
        );
    }
}
