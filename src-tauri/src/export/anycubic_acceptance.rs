use super::presets::{library, ExportSelection, FilamentPreset, ANYCUBIC_SLICER_NEXT};
use super::threemf::export_3mf;
use crate::mesh::model::MeshModel;

fn colour_bands(slots: usize) -> MeshModel {
    let sides = 12u32;
    let mut mesh = MeshModel::new();
    let colors: Vec<_> = (0..slots)
        .map(|i| {
            let rgb = (0x421218 + i * 15_485_867) % 0xFF_FFFF;
            [(rgb >> 16) as u8, (rgb >> 8) as u8, rgb as u8, 255]
        })
        .collect();
    for ring in 0..=slots {
        for i in 0..sides {
            let angle = std::f32::consts::TAU * i as f32 / sides as f32;
            mesh.vertices
                .push([6.0 * angle.cos(), 6.0 * angle.sin(), ring as f32 * 1.2]);
        }
    }
    for (ring, &colour) in colors.iter().enumerate() {
        for i in 0..sides {
            let a = ring as u32 * sides + i;
            let b = ring as u32 * sides + (i + 1) % sides;
            mesh.faces
                .extend([[a, b, a + sides], [b, b + sides, a + sides]]);
            mesh.face_colors.extend([colour; 2]);
        }
    }
    let top_ring = slots as u32 * sides;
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
