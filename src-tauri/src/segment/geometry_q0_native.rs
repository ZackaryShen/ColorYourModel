use std::collections::BTreeSet;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Instant;

use serde_json::json;

use super::run_geometry_fusion;
use crate::mesh::{loader::build_mesh_indices, model::MeshModel};
use crate::native_review::{check_editor_budget, write_json, write_mesh_buffers};
use crate::threemf::MAX_EDITOR_FACES;

fn read_buffer(input: &Path, name: &str, stride: u64, max: usize) -> Vec<u8> {
    let path = input.join(name);
    let metadata = fs::symlink_metadata(&path).expect("native input buffer");
    let size = metadata.len();
    assert!(
        metadata.is_file() && size > 0 && size % stride == 0 && size / stride <= max as u64,
        "invalid native buffer {path:?} ({size} bytes)"
    );
    let bytes = fs::read(&path).expect("read native input buffer");
    assert_eq!(bytes.len() as u64, size, "native input changed: {path:?}");
    bytes
}

fn read_triplets<T>(bytes: &[u8], decode: fn([u8; 4]) -> T) -> Vec<[T; 3]> {
    bytes
        .chunks_exact(12)
        .map(|triangle| {
            std::array::from_fn(|i| decode(triangle[4 * i..4 * i + 4].try_into().unwrap()))
        })
        .collect()
}

fn run_case(input: &Path, output: &Path) {
    let started = Instant::now();
    let source_vertices = read_buffer(input, "v", 12, MAX_EDITOR_FACES * 3);
    let source_faces = read_buffer(input, "f", 12, MAX_EDITOR_FACES);
    let source_labels = read_buffer(input, "labels", 4, MAX_EDITOR_FACES);
    let mut mesh = MeshModel::new();
    mesh.vertices = read_triplets(&source_vertices, f32::from_le_bytes);
    mesh.faces = read_triplets(&source_faces, u32::from_le_bytes);
    mesh.segment_labels = source_labels
        .chunks_exact(4)
        .map(|word| u32::from_le_bytes(word.try_into().unwrap()))
        .collect();

    let face_count = mesh.faces.len();
    check_editor_budget(mesh.vertices.len(), face_count).unwrap();
    assert!(mesh.vertices.iter().flatten().all(|v| v.is_finite()));
    assert!(mesh
        .faces
        .iter()
        .flatten()
        .all(|&i| (i as usize) < mesh.vertices.len()));
    assert_eq!(mesh.segment_labels.len(), face_count);
    assert!(mesh.segment_labels.iter().all(|&label| label == 1));

    let silent = |_, _: &str| {};
    mesh.compute_normals();
    mesh.compute_bbox();
    mesh.init_default_colors();
    build_mesh_indices(&mut mesh, &silent);
    let setup_ms = started.elapsed().as_secs_f64() * 1000.0;

    // SeedPanel calls fuseSegmentation(2, 0, 5°, …). Q0 has no eye regions.
    let (result, channels, durations) =
        run_geometry_fusion(&mut mesh, 2, 0, 5.0, &[], silent).unwrap();
    assert_eq!(result.segment_labels.len(), face_count);
    assert_eq!(result.segment_labels, mesh.segment_labels);

    let stage = tempfile::tempdir_in(output.parent().unwrap()).unwrap();
    write_mesh_buffers(
        stage.path(),
        &mesh.vertices,
        &mesh.faces,
        result.segment_labels.iter().copied(),
    )
    .unwrap();
    assert_eq!(fs::read(stage.path().join("v")).unwrap(), source_vertices);
    assert_eq!(fs::read(stage.path().join("f")).unwrap(), source_faces);
    let [planar, multiview, dihedral] = channels;
    let [planar_ms, multiview_ms, dihedral_ms, vote_ms, total_ms] = durations;
    write_json(&stage.path().join("metrics.json"), &json!({
        "partitionMode": "q0",
        "parameters": {"cutThreshold": 2, "minRegionFaces": 0, "dihedralDeg": 5, "eyeSets": 0, "mergePolicy": "standard"},
        "inputVertexCount": mesh.vertices.len(),
        "inputFaceCount": face_count,
        "inputLabel": 1,
        "vertexBytesPreserved": true,
        "faceBytesPreserved": true,
        "regionCount": result.region_count,
        "movedFaces": result.moved_faces,
        "regionSizes": {"min": result.region_size_min, "max": result.region_size_max, "median": result.region_size_median},
        "merge": {"before": result.regions_before_merge, "after": result.regions_after_merge, "passes": result.merge_passes, "minFaces": result.min_faces},
        "channels": {"planar": planar, "multiview": multiview, "dihedral": dihedral, "eye": 0},
        "edgeVotes": {"total": result.edge_total, "cut": result.edge_cut, "planar": result.planar_cut_votes,
            "multiview": result.multiview_cut_votes, "dihedral": result.dihedral_cut_votes},
        "setupMs": setup_ms,
        "durationsMs": {"planar": planar_ms, "multiview": multiview_ms, "dihedral": dihedral_ms, "vote": vote_ms, "total": total_ms}
    })).unwrap();
    fs::rename(stage.path(), output)
        .expect("publish the completed native buffers and measurements");
    println!(
        "{}: {face_count} faces, {} regions, {total_ms} ms",
        input.file_name().unwrap().to_string_lossy(),
        result.region_count
    );
}

#[test]
#[ignore = "set CYM_Q0_WHITE_INPUTS, CYM_Q0_CASES and CYM_Q0_NATIVE_OUTPUT"]
fn q0_native_white_baseline() {
    let env_path = |key: &str| PathBuf::from(env::var_os(key).expect(key));
    let input = env_path("CYM_Q0_WHITE_INPUTS").canonicalize().unwrap();
    let output = env_path("CYM_Q0_NATIVE_OUTPUT");
    let cases = env::var("CYM_Q0_CASES").expect("comma-separated anonymous case IDs");
    let mut seen = BTreeSet::new();
    let sources: Vec<_> = cases
        .split(',')
        .map(|id| {
            assert!(
                !id.is_empty() && id.len() <= 32 && id.bytes().all(|b| b.is_ascii_alphanumeric())
            );
            assert!(seen.insert(id), "duplicate case ID {id}");
            let path = input.join(id).canonicalize().unwrap();
            assert_eq!(
                path.parent(),
                Some(input.as_path()),
                "case escapes the native input directory"
            );
            (id, path)
        })
        .collect();
    let parent = output
        .parent()
        .and_then(|path| path.canonicalize().ok())
        .expect("existing output parent");
    assert!(
        !parent.starts_with(&input),
        "output must be outside the input tree"
    );
    fs::create_dir(&output).expect("new native output directory");
    for (id, source) in sources {
        run_case(&source, &output.join(id));
    }
}
