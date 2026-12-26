use std::fs::{self, File};
use std::io::{self, Read};
use std::path::Path;
use std::time::Instant;

use serde_json::{json, Value};

use super::{receipt, FORMAT_VERSION};
use crate::mesh::{exchange::validate_geometry, loader::build_mesh_indices, model::MeshModel};
use crate::native_review::{check_editor_budget, write_json, write_label_buffer};
use crate::segment::geometry_fusion::run_geometry_fusion;
use crate::threemf::MAX_EDITOR_FACES;

const CUT_THRESHOLD: i32 = 2;
const MIN_REGION_FACES: u32 = 0;
const DIHEDRAL_DEG: f32 = 5.0;
// Desktop adjacency connects every pair at a shared edge, even on a non-manifold edge.
const MAX_ADJACENCY_PAIRS: u64 = 3 * MAX_EDITOR_FACES as u64;

fn read_buffer(path: &Path, stride: usize, limit: usize) -> Result<Vec<u8>, String> {
    let read_error = |error| format!("Could not read {}: {error}", path.display());
    let initial = path.symlink_metadata().map_err(read_error)?;
    let size = initial.len();
    if !initial.is_file()
        || size == 0
        || size % stride as u64 != 0
        || size > (stride * limit) as u64
    {
        return Err(format!(
            "Expected {} to be a nonempty regular buffer with at most {limit} {stride}-byte records",
            path.display()
        ));
    }
    let mut file = File::open(path).map_err(read_error)?;
    let opened = file.metadata().map_err(read_error)?;
    if !opened.is_file() || opened.len() != size {
        return Err(format!("Buffer changed while opening {}", path.display()));
    }

    let mut bytes = Vec::new();
    bytes
        .try_reserve_exact(size as usize)
        .map_err(|e| e.to_string())?;
    bytes.resize(size as usize, 0);
    file.read_exact(&mut bytes).map_err(read_error)?;
    if file.read(&mut [0]).map_err(read_error)? != 0 {
        return Err(format!("Buffer grew while reading {}", path.display()));
    }
    Ok(bytes)
}

fn stage_triplets<T>(
    input: &Path,
    stage: &Path,
    name: &str,
    limit: usize,
    decode: fn([u8; 4]) -> T,
) -> Result<Vec<[T; 3]>, String> {
    let bytes = read_buffer(&input.join(name), 12, limit)?;
    let mut triples = Vec::new();
    triples
        .try_reserve_exact(bytes.len() / 12)
        .map_err(|e| e.to_string())?;
    for triple in bytes.chunks_exact(12) {
        triples.push(std::array::from_fn(|axis| {
            let i = axis * 4;
            decode([triple[i], triple[i + 1], triple[i + 2], triple[i + 3]])
        }));
    }
    fs::write(stage.join(name), bytes).map_err(|e| format!("Could not stage {name}: {e}"))?;
    Ok(triples)
}

fn check_adjacency_budget(faces: &[[u32; 3]], limit: u64) -> Result<(), String> {
    let mut edges = Vec::new();
    edges
        .try_reserve_exact(faces.len() * 3)
        .map_err(|e| e.to_string())?;
    for &[a, b, c] in faces {
        for (lhs, rhs) in [(a, b), (b, c), (c, a)] {
            edges.push((u64::from(lhs.min(rhs)) << 32) | u64::from(lhs.max(rhs)));
        }
    }
    edges.sort_unstable();
    let mut pairs = 0;
    for incident in edges.chunk_by(|a, b| a == b) {
        let count = incident.len() as u64;
        pairs += count * (count - 1) / 2;
        if pairs > limit {
            return Err(format!(
                "Mesh adjacency exceeds its {limit} edge-pair budget"
            ));
        }
    }
    Ok(())
}

fn fuse(input: &Path, stage: &Path) -> Result<Value, String> {
    let started = Instant::now();
    let mut mesh = MeshModel::new();
    mesh.vertices = stage_triplets(input, stage, "v", MAX_EDITOR_FACES * 3, f32::from_le_bytes)?;
    mesh.faces = stage_triplets(input, stage, "f", MAX_EDITOR_FACES, u32::from_le_bytes)?;
    let (vertex_count, face_count) = (mesh.vertices.len(), mesh.faces.len());
    check_editor_budget(vertex_count, face_count)?;
    validate_geometry(&mesh.vertices, &mesh.faces)?;
    let white_labels = read_buffer(&input.join("labels"), 4, face_count)?;
    if white_labels.len() / 4 != face_count {
        return Err("Expected one white label per face".into());
    }
    if white_labels
        .chunks_exact(4)
        .any(|label| label != 1u32.to_le_bytes())
    {
        return Err("Input labels must all be 1 (anonymous white geometry)".into());
    }
    drop(white_labels);
    check_adjacency_budget(&mesh.faces, MAX_ADJACENCY_PAIRS)?;
    mesh.segment_labels.resize(face_count, 1);

    let silent = |_, _: &str| {};
    mesh.compute_normals();
    mesh.compute_bbox();
    mesh.init_default_colors();
    build_mesh_indices(&mut mesh, &silent);
    let setup_ms = started.elapsed().as_secs_f64() * 1000.0;
    let (
        result,
        [planar, multiview, dihedral],
        [planar_ms, multiview_ms, dihedral_ms, vote_ms, total_ms],
    ) = run_geometry_fusion(
        &mut mesh,
        CUT_THRESHOLD,
        MIN_REGION_FACES,
        DIHEDRAL_DEG,
        &[],
        silent,
    )?;
    if result.segment_labels.len() != face_count || result.segment_labels != mesh.segment_labels {
        return Err("Fusion produced inconsistent face labels".into());
    }
    write_label_buffer(stage, result.segment_labels.into_iter())?;
    write_json(
        &stage.join("metrics.json"),
        &json!({
            "formatVersion": FORMAT_VERSION,
            "partitionMode": "q0",
            "parameters": {"cutThreshold": CUT_THRESHOLD, "minRegionFaces": MIN_REGION_FACES,
                "dihedralDeg": DIHEDRAL_DEG as u32, "eyeSets": 0, "mergePolicy": "standard"},
            "inputVertexCount": vertex_count,
            "inputFaceCount": face_count,
            "inputLabel": 1,
            "vertexBytesPreserved": true,
            "faceBytesPreserved": true,
            "regionCount": result.region_count,
            "movedFaces": result.moved_faces,
            "regionSizes": {"min": result.region_size_min, "max": result.region_size_max,
                "median": result.region_size_median},
            "merge": {"before": result.regions_before_merge, "after": result.regions_after_merge,
                "passes": result.merge_passes, "minFaces": result.min_faces},
            "channels": {"planar": planar, "multiview": multiview, "dihedral": dihedral, "eye": 0},
            "edgeVotes": {"total": result.edge_total, "cut": result.edge_cut, "planar": result.planar_cut_votes,
                "multiview": result.multiview_cut_votes, "dihedral": result.dihedral_cut_votes},
            "setupMs": setup_ms,
            "durationsMs": {"planar": planar_ms, "multiview": multiview_ms, "dihedral": dihedral_ms,
                "vote": vote_ms, "total": total_ms},
        }),
    )?;

    let mut response = receipt("fuse-white", vertex_count, face_count);
    response["partitionMode"] = "q0".into();
    response["regionCount"] = result.region_count.into();
    Ok(response)
}

pub(super) fn execute(input: &Path, parent: &Path, output: &Path) -> Result<Value, String> {
    if !input
        .symlink_metadata()
        .map_err(|e| e.to_string())?
        .is_dir()
    {
        return Err("Expected a regular white input directory".into());
    }
    let input = input.canonicalize().map_err(|e| e.to_string())?;
    let parent = parent.canonicalize().map_err(|e| e.to_string())?;
    if parent.starts_with(&input) {
        return Err("Choose an output directory outside the white input".into());
    }
    let output = parent.join(output.file_name().ok_or("Choose a new output directory")?);
    let stage = tempfile::Builder::new()
        .prefix(".cym-native-")
        .tempdir_in(parent)
        .map_err(|e| format!("Could not create a private staging directory: {e}"))?;
    let result = fuse(&input, stage.path())?;
    publish_new_directory(stage.path(), &output)
        .map_err(|e| format!("Could not publish completed output: {e}"))?;
    let _ = stage.keep();
    Ok(result)
}

#[cfg(any(target_os = "macos", target_os = "linux"))]
fn publish_new_directory(from: &Path, to: &Path) -> io::Result<()> {
    use std::ffi::{c_char, c_int, c_uint, CString};
    use std::os::unix::ffi::OsStrExt;

    let source = CString::new(from.as_os_str().as_bytes())?;
    let destination = CString::new(to.as_os_str().as_bytes())?;
    #[cfg(target_os = "macos")]
    let result = {
        const RENAME_EXCL: c_uint = 0x4;
        extern "C" {
            fn renamex_np(from: *const c_char, to: *const c_char, flags: c_uint) -> c_int;
        }
        // SAFETY: both pointers address live, NUL-terminated paths.
        unsafe { renamex_np(source.as_ptr(), destination.as_ptr(), RENAME_EXCL) }
    };
    #[cfg(target_os = "linux")]
    let result = {
        const AT_FDCWD: c_int = -100;
        const RENAME_NOREPLACE: c_uint = 1;
        extern "C" {
            fn renameat2(
                old_dir: c_int,
                from: *const c_char,
                new_dir: c_int,
                to: *const c_char,
                flags: c_uint,
            ) -> c_int;
        }
        // SAFETY: both pointers address live, NUL-terminated paths.
        unsafe {
            renameat2(
                AT_FDCWD,
                source.as_ptr(),
                AT_FDCWD,
                destination.as_ptr(),
                RENAME_NOREPLACE,
            )
        }
    };
    if result == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

#[cfg(windows)]
fn publish_new_directory(from: &Path, to: &Path) -> io::Result<()> {
    use std::os::windows::ffi::OsStrExt;

    let wide = |path: &Path| -> io::Result<Vec<u16>> {
        let mut buffer: Vec<_> = path.as_os_str().encode_wide().collect();
        if buffer.contains(&0) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "Invalid output path",
            ));
        }
        buffer.push(0);
        Ok(buffer)
    };
    let source = wide(from)?;
    let destination = wide(to)?;
    #[link(name = "kernel32")]
    extern "system" {
        fn MoveFileExW(from: *const u16, to: *const u16, flags: u32) -> i32;
    }
    // SAFETY: both pointers address live, NUL-terminated paths.
    if unsafe { MoveFileExW(source.as_ptr(), destination.as_ptr(), 0) } == 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(())
    }
}

#[cfg(not(any(target_os = "macos", target_os = "linux", windows)))]
fn publish_new_directory(_: &Path, _: &Path) -> io::Result<()> {
    Err(io::Error::new(
        io::ErrorKind::Unsupported,
        "Atomic directory publication unavailable",
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::native_review::write_mesh_buffers;

    fn fixture(parent: &Path) -> std::path::PathBuf {
        let input = parent.join("white");
        fs::create_dir(&input).unwrap();
        let vertices = [
            [-0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [1.0, 0.0, 0.0],
            [3.0, 1.0, 0.0],
            [4.0, 0.0, 0.0],
            [3.0, 0.0, 0.0],
        ];
        write_mesh_buffers(
            &input,
            &vertices,
            &[[5, 3, 4], [0, 2, 1]],
            [1; 2].into_iter(),
        )
        .unwrap();
        input
    }

    #[test]
    fn publishes_q0_alongside_unchanged_geometry_and_keeps_white_original() {
        let root = tempfile::tempdir().unwrap();
        let input = fixture(root.path());
        let output = root.path().join("fused");
        let response = execute(&input, root.path(), &output).unwrap();
        assert_eq!(response["operation"], "fuse-white");
        assert_eq!(response["regionCount"], 2);
        assert_eq!(response["faceCount"], 2);
        for file in ["v", "f"] {
            assert_eq!(
                fs::read(input.join(file)).unwrap(),
                fs::read(output.join(file)).unwrap()
            );
        }
        assert_eq!(
            fs::read(input.join("labels")).unwrap(),
            [1, 0, 0, 0, 1, 0, 0, 0]
        );
        let fused_bytes = fs::read(output.join("labels")).unwrap();
        assert_eq!(fused_bytes.len(), 8);
        let (first, second) = fused_bytes.split_at(4);
        let first = u32::from_le_bytes(first.try_into().unwrap());
        let second = u32::from_le_bytes(second.try_into().unwrap());
        assert!(first > 0 && second > 0);
        assert_ne!(first, second);
        let metrics: Value =
            serde_json::from_slice(&fs::read(output.join("metrics.json")).unwrap()).unwrap();
        assert_eq!(metrics["parameters"]["cutThreshold"], CUT_THRESHOLD);
        assert_eq!(metrics["parameters"]["minRegionFaces"], MIN_REGION_FACES);
        assert_eq!(metrics["parameters"]["dihedralDeg"], 5);
        assert_eq!(metrics["channels"]["eye"], 0);
        assert_eq!(metrics["regionCount"], response["regionCount"]);
    }

    #[test]
    fn rejects_invalid_buffers_without_publishing_or_leaving_staging() {
        let cases = [
            ("v", vec![0; 11], "12-byte records"),
            ("v", f32::NAN.to_le_bytes().repeat(3), "non-finite"),
            (
                "f",
                [0, 0, 0, 0, 1, 0, 0, 0, 6, 0, 0, 0].to_vec(),
                "out of range",
            ),
            (
                "labels",
                1u32.to_le_bytes().to_vec(),
                "one white label per face",
            ),
            (
                "labels",
                [1u32.to_le_bytes(), 2u32.to_le_bytes()].concat(),
                "must all be 1",
            ),
        ];
        for (name, bytes, expected) in cases {
            let root = tempfile::tempdir().unwrap();
            let input = fixture(root.path());
            fs::write(input.join(name), &bytes).unwrap();
            let output = root.path().join("fused");
            let error = execute(&input, root.path(), &output).unwrap_err();
            assert!(error.contains(expected), "{error}");
            assert_eq!(fs::read(input.join(name)).unwrap(), bytes);
            assert_eq!(root.path().read_dir().unwrap().count(), 1);
        }
    }

    #[test]
    fn bounds_graph_edges_for_non_manifold_input() {
        let faces = [[0, 1, 2], [1, 0, 3], [0, 1, 4]];
        assert!(check_adjacency_budget(&faces, 3).is_ok());
        assert!(check_adjacency_budget(&faces, 2).is_err());
    }

    #[test]
    fn denies_an_oversize_or_linked_buffer_before_decoding() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("v");
        File::create(&path).unwrap().set_len(24).unwrap();
        assert!(read_buffer(&path, 12, 1).is_err());
        #[cfg(unix)]
        {
            let link = root.path().join("linked");
            std::os::unix::fs::symlink(&path, &link).unwrap();
            assert!(read_buffer(&link, 12, 2).is_err());
        }
    }

    #[test]
    fn atomically_refuses_an_existing_directory_even_if_empty() {
        let root = tempfile::tempdir().unwrap();
        let source = root.path().join("staged");
        let destination = root.path().join("published");
        fs::create_dir(&source).unwrap();
        fs::write(source.join("v"), [7]).unwrap();
        fs::create_dir(&destination).unwrap();
        assert!(publish_new_directory(&source, &destination).is_err());
        assert_eq!(destination.read_dir().unwrap().count(), 0);
        assert_eq!(fs::read(source.join("v")).unwrap(), [7]);
    }
}
