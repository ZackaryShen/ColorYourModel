use super::presets::{library, ExportSelection, FilamentPreset, ANYCUBIC_SLICER_NEXT};
use super::threemf::export_3mf;
use crate::mesh::model::MeshModel;

fn colour_bands(slots: usize) -> MeshModel {
    colour_bands_with_resolution(slots, 12, 1)
}

fn colour_bands_with_resolution(slots: usize, sides: u32, rings_per_colour: usize) -> MeshModel {
    let ring_count = slots * rings_per_colour;
    let mut mesh = MeshModel::new();
    let colors: Vec<_> = (0..slots)
        .map(|i| {
            let rgb = (0x421218 + i * 15_485_867) % 0xFF_FFFF;
            [(rgb >> 16) as u8, (rgb >> 8) as u8, rgb as u8, 255]
        })
        .collect();
    for ring in 0..=ring_count {
        let z = ring as f32 * 1.2 / rings_per_colour as f32;
        for i in 0..sides {
            let angle = std::f32::consts::TAU * i as f32 / sides as f32;
            mesh.vertices
                .push([6.0 * angle.cos(), 6.0 * angle.sin(), z]);
        }
    }
    for ring in 0..ring_count {
        let colour = colors[ring / rings_per_colour];
        for i in 0..sides {
            let a = ring as u32 * sides + i;
            let b = ring as u32 * sides + (i + 1) % sides;
            mesh.faces
                .extend([[a, b, a + sides], [b, b + sides, a + sides]]);
            mesh.face_colors.extend([colour; 2]);
        }
    }
    let top_ring = ring_count as u32 * sides;
    let bottom = top_ring + sides;
    let top = bottom + 1;
    mesh.vertices
        .extend([[0.0, 0.0, 0.0], [0.0, 0.0, slots as f32 * 1.2]]);
    for i in 0..sides {
        let next = (i + 1) % sides;
        mesh.faces
            .extend([[bottom, next, i], [top, top_ring + i, top_ring + next]]);
        mesh.face_colors.extend([colors[0], colors[slots - 1]]);
    }
    mesh.compute_bbox();
    mesh
}

fn temperature(preset: &FilamentPreset, key: &str) -> Option<u32> {
    preset.config.get(key)?.get(0)?.as_str()?.parse().ok()
}

fn temperatures_fit(source: &FilamentPreset, target: &FilamentPreset) -> bool {
    let Some(low) = temperature(target, "nozzle_temperature_range_low") else {
        return false;
    };
    let Some(high) = temperature(target, "nozzle_temperature_range_high") else {
        return false;
    };
    [
        "nozzle_temperature",
        "nozzle_temperature_HS",
        "nozzle_temperature_BRASS",
        "nozzle_temperature_initial_layer",
        "nozzle_temperature_initial_layer_HS",
        "nozzle_temperature_initial_layer_BRASS",
    ]
    .iter()
    .filter_map(|key| temperature(source, key))
    .all(|temp| (low..=high).contains(&temp))
}

#[test]
#[ignore = "generates projects for the official Anycubic Slicer Next CLI"]
fn emit_anycubic_acceptance_matrix() {
    let Some(directory) = std::env::var_os("CYM_ANYCUBIC_MATRIX_DIR") else {
        return;
    };
    let directory = std::path::PathBuf::from(directory);
    std::fs::create_dir_all(&directory).unwrap();
    let monochrome = colour_bands(1);
    let mut manifest = Vec::new();
    for machine in library()
        .iter()
        .filter(|m| m.model_ids.contains_key(ANYCUBIC_SLICER_NEXT))
    {
        for variant in &machine.variants {
            let nozzle = &variant.nozzle_diameter;
            let mut emit =
                |mesh: &MeshModel, process: &str, filaments: Vec<String>, slots: usize| {
                    let case = format!("case-{:04}.3mf", manifest.len());
                    let selection = ExportSelection {
                        machine_id: machine.id.clone(),
                        nozzle_diameter: nozzle.clone(),
                        process_name: process.to_string(),
                        filament_names: filaments,
                        target_slicer: ANYCUBIC_SLICER_NEXT.to_string(),
                    };
                    export_3mf(mesh, &directory.join(&case), Some(&selection), &|_, _| {})
                        .unwrap_or_else(|err| panic!("{} {process} {err}", variant.preset_name));
                    manifest.push(serde_json::json!({
                        "file": case,
                        "printer": variant.preset_name,
                        "process": process,
                        "filaments": selection.filament_names,
                        "slots": slots,
                    }));
                };
            let processes = machine
                .processes
                .iter()
                .filter(|p| p.nozzles.contains(nozzle));
            let filaments: Vec<_> = machine
                .filaments
                .iter()
                .filter(|f| f.nozzles.contains(nozzle))
                .collect();
            for process in processes {
                for filament in &filaments {
                    emit(&monochrome, &process.name, vec![filament.name.clone()], 1);
                }
            }
            let slots = machine.max_color_slots.unwrap();
            if slots > 1 {
                let process = variant.config["default_print_profile"].as_str().unwrap();
                emit(
                    &colour_bands(slots),
                    process,
                    vec![filaments[0].name.clone(); slots],
                    slots,
                );
                let base = filaments[0];
                // Alternate two distinct PLA presets accepted by the slicer's
                // stock nozzle-temperature checks.
                if let Some(other) = filaments.iter().copied().find(|f| {
                    f.name != base.name
                        && f.material.as_deref() == Some("PLA")
                        && temperatures_fit(f, base)
                        && temperatures_fit(base, f)
                }) {
                    let pair = [&base.name, &other.name];
                    let names = (0..slots).map(|i| pair[i % 2].clone()).collect();
                    emit(&colour_bands(slots), process, names, slots);
                }
            }
        }
    }
    std::fs::write(
        directory.join("manifest.json"),
        serde_json::to_vec_pretty(&manifest).unwrap(),
    )
    .unwrap();
}

#[test]
#[ignore = "generates multi-plate, texture and projection cases for the Anycubic CLI"]
fn emit_anycubic_feature_cases() {
    use super::texture_mapping::{
        preview_for_target, TextureColorAssignment, TextureExportSnapshot, TextureSlotMapping,
    };
    use super::threemf::{export_project_3mf, write_mapped_texture_3mf, ProjectPlate};
    use crate::mesh::model::GradientSample;

    let directory = std::path::PathBuf::from(std::env::var_os("CYM_ANYCUBIC_FEATURE_DIR").unwrap());
    std::fs::create_dir_all(&directory).unwrap();
    let select = ExportSelection {
        machine_id: "anycubic_kobra_s1".into(),
        nozzle_diameter: "0.4".into(),
        process_name: "0.20mm Standard @Anycubic Kobra S1 0.4 nozzle".into(),
        filament_names: vec!["Anycubic PLA @Anycubic Kobra S1 0.4 nozzle".into()],
        target_slicer: ANYCUBIC_SLICER_NEXT.into(),
    };
    if std::env::var_os("CYM_ANYCUBIC_DENSE_SAMPLE").is_some() {
        let dense = colour_bands_with_resolution(4, 1000, 186);
        assert_eq!(dense.faces.len(), 1_490_000);
        export_3mf(
            &dense,
            &directory.join("dense.3mf"),
            Some(&select),
            &|_, _| {},
        )
        .unwrap();
    }
    let solid = colour_bands(2);
    let from = solid.face_colors[0];
    let to = solid.face_colors[24];
    let mut gradient = colour_bands(16);
    for (index, face) in gradient.faces.iter().enumerate() {
        let z: f32 = face
            .iter()
            .map(|&i| gradient.vertices[i as usize][2] / 3.0)
            .sum();
        let sample = GradientSample {
            from,
            to,
            mix: (z / 19.2 * 65535.0).round() as u16,
            ramp_id: 0,
        };
        gradient.face_colors[index] = sample.rgba();
        gradient.gradient_faces.insert(index as u32, sample);
    }
    let plates = [
        ProjectPlate {
            name: "Native gradient".into(),
            mesh: &gradient,
        },
        ProjectPlate {
            name: "Two solid bands".into(),
            mesh: &solid,
        },
    ];
    export_project_3mf(
        &plates,
        1,
        &directory.join("multiplate.3mf"),
        Some(&select),
        None,
        &|_, _| {},
    )
    .unwrap();

    let export_mapping = |name: &str,
                          mesh: &MeshModel,
                          selection: &ExportSelection,
                          assignments: Vec<TextureColorAssignment>| {
        let state = preview_for_target(mesh, Some(&selection.target_slicer)).unwrap();
        let mapping = TextureSlotMapping {
            selection: selection.clone(),
            nominal_colors: vec![
                Some([from[0], from[1], from[2]]),
                Some([to[0], to[1], to[2]]),
            ],
            assignments,
        };
        let snapshot = TextureExportSnapshot::build(mesh, &state.revision, &mapping).unwrap();
        write_mapped_texture_3mf(
            &ProjectPlate {
                name: name.into(),
                mesh,
            },
            &directory.join(format!("{name}.3mf")),
            &snapshot,
            &|_, _| {},
        )
        .unwrap();
    };
    let mut texture = colour_bands(2);
    texture.texture_painting = true;
    export_mapping(
        "texture",
        &texture,
        &select,
        vec![
            TextureColorAssignment {
                rgb: [from[0], from[1], from[2]],
                slot: 4,
            },
            TextureColorAssignment {
                rgb: [to[0], to[1], to[2]],
                slot: 2,
            },
        ],
    );

    gradient.gradient_faces.remove(&0);
    gradient.face_colors[0] = [0, 255, 0, 255];
    gradient.projection_faces.insert(0);
    export_mapping(
        "projection",
        &gradient,
        &select,
        vec![TextureColorAssignment {
            rgb: [0, 255, 0],
            slot: 4,
        }],
    );

    let mut many_colors = colour_bands(19);
    many_colors.texture_painting = true;
    let machine = library()
        .iter()
        .find(|m| m.id == "anycubic_kobra_x")
        .unwrap();
    let variant = machine.variant("0.4").unwrap();
    let kobra_x = ExportSelection {
        machine_id: machine.id.clone(),
        process_name: variant.config["default_print_profile"]
            .as_str()
            .unwrap()
            .into(),
        filament_names: vec![],
        ..select.clone()
    };
    let mapped: Vec<_> = (0..19)
        .map(|i| {
            let [r, g, b, _] = many_colors.face_colors[24 * i];
            TextureColorAssignment {
                rgb: [r, g, b],
                slot: i as u8 + 1,
            }
        })
        .collect();
    export_mapping("texture-19", &many_colors, &kobra_x, mapped);

    let layout: Vec<_> = (1..=5)
        .map(|i| ProjectPlate {
            name: format!("Layout plate {i}"),
            mesh: &solid,
        })
        .collect();
    export_project_3mf(
        &layout,
        4,
        &directory.join("layout.3mf"),
        Some(&select),
        None,
        &|_, _| {},
    )
    .unwrap();
}
