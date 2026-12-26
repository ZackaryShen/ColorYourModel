use std::collections::BTreeMap;
use std::env;
use std::ffi::{OsStr, OsString};
use std::fs::{self, DirBuilder, File, OpenOptions};
use std::io::{self, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use serde::de::DeserializeOwned;
use serde_json::{json, Value};

use crate::mesh::loader::load_stl;
use crate::native_review::{
    build_review_mesh, check_editor_budget, read_review, review_readback, write_checked_review,
    write_json, write_mesh_buffers, write_trace, ReviewGeometry, ReviewLabels, ReviewMetadata,
};
use crate::threemf::load_plate_with_white_topology;

#[path = "native_fuse_white.rs"]
mod fuse_white;

const PROTOCOL_VERSION: u8 = 1;
const FORMAT_VERSION: u8 = 1;
const OPERATIONS: [&str; 4] = ["prepare-white", "export-review", "readback-review", "fuse-white"];
const USAGE: &str = "cym-native --protocol
cym-native --version
cym-native prepare-white --input FILE --plate INDEX --out NEW_DIR
cym-native export-review --geometry FILE --labels FILE --metadata FILE --out NEW_DIR
cym-native readback-review --input FILE.3mf --plate INDEX --out NEW_DIR
cym-native fuse-white --input WHITE_DIR --out NEW_DIR

Plate indices start at zero. The output directory must be new.
";

const MAX_GEOMETRY_JSON: u64 = 768 * 1024 * 1024;
const MAX_LABELS_JSON: u64 = 48 * 1024 * 1024;
const MAX_METADATA_JSON: u64 = 32 * 1024 * 1024;

enum Command {
    Prepare {
        input: PathBuf,
        plate: usize,
        output: PathBuf,
    },
    Export {
        geometry: PathBuf,
        labels: PathBuf,
        metadata: PathBuf,
        output: PathBuf,
    },
    Readback {
        input: PathBuf,
        plate: usize,
        output: PathBuf,
    },
    FuseWhite {
        input: PathBuf,
        output: PathBuf,
    },
}

fn parse(mut arguments: impl Iterator<Item = OsString>) -> Result<Command, String> {
    let command = arguments.next().ok_or("Expected a command")?;
    let allowed: &[&str] = match command.to_str() {
        Some("prepare-white" | "readback-review") => &["--input", "--plate", "--out"],
        Some("export-review") => &["--geometry", "--labels", "--metadata", "--out"],
        Some("fuse-white") => &["--input", "--out"],
        _ => return Err("Unknown command".into()),
    };
    let mut options = BTreeMap::new();
    while let Some(key) = arguments.next() {
        let flag = key.to_str().ok_or("Invalid argument name")?;
        if !allowed.contains(&flag) {
            return Err(format!("Unknown option {flag}"));
        }
        let value = arguments
            .next()
            .ok_or_else(|| format!("Expected a value for {flag}"))?;
        if options.contains_key(OsStr::new(flag)) {
            return Err(format!("Repeated option {flag}"));
        }
        options.insert(key, value);
    }
    let path = |key: &str| {
        options
            .get(OsStr::new(key))
            .filter(|value| !value.is_empty())
            .map(PathBuf::from)
            .ok_or_else(|| format!("Expected {key}"))
    };
    let output = path("--out")?;
    if command == "export-review" {
        return Ok(Command::Export {
            geometry: path("--geometry")?,
            labels: path("--labels")?,
            metadata: path("--metadata")?,
            output,
        });
    }
    if command == "fuse-white" {
        return Ok(Command::FuseWhite {
            input: path("--input")?,
            output,
        });
    }
    let plate = options
        .get(OsStr::new("--plate"))
        .map(|raw| {
            raw.to_str()
                .and_then(|value| value.parse::<usize>().ok())
                .ok_or("Expected a non-negative plate index")
        })
        .transpose()?
        .unwrap_or(0);
    let input = path("--input")?;
    Ok(if command == "prepare-white" {
        Command::Prepare {
            input,
            plate,
            output,
        }
    } else {
        Command::Readback {
            input,
            plate,
            output,
        }
    })
}

fn read_json<T: DeserializeOwned>(path: &Path, limit: u64) -> Result<T, String> {
    let validate = |meta: fs::Metadata| {
        if !meta.is_file() || meta.len() > limit {
            return Err(format!(
                "Expected a regular JSON file no larger than {limit} bytes"
            ));
        }
        Ok(())
    };
    let open_error = |error| format!("Could not read {}: {error}", path.display());
    validate(path.metadata().map_err(open_error)?)?;
    let file = File::open(path).map_err(open_error)?;
    validate(file.metadata().map_err(open_error)?)?;
    serde_json::from_reader(BufReader::new(file.take(limit + 1)))
        .map_err(|e| format!("Invalid JSON in {}: {e}", path.display()))
}

fn file_extension(path: &Path) -> Result<String, String> {
    if !path.metadata().is_ok_and(|metadata| metadata.is_file()) {
        return Err(format!(
            "Expected a regular input file at {}",
            path.display()
        ));
    }
    path.extension()
        .and_then(OsStr::to_str)
        .map(str::to_ascii_lowercase)
        .ok_or_else(|| "Expected an input file extension".into())
}

fn receipt(operation: &str, vertex_count: usize, face_count: usize) -> Value {
    json!({
        "protocolVersion": PROTOCOL_VERSION, "operation": operation, "formatVersion": FORMAT_VERSION,
        "vertexCount": vertex_count, "faceCount": face_count,
    })
}

fn prepare_white(input: &Path, plate: usize, stage: &Path) -> Result<Value, String> {
    let progress = |_, _: &str| {};
    let (mesh, trace) = match file_extension(input)?.as_str() {
        "3mf" => {
            let (mesh, trace) = load_plate_with_white_topology(input, plate, &progress)?;
            (mesh, Some(trace))
        }
        "stl" if plate == 0 => (load_stl(input, &progress)?, None),
        _ => return Err("Provide a 3MF plate or an STL with plate zero".into()),
    };
    check_editor_budget(mesh.vertices.len(), mesh.faces.len())?;
    let (vertices, faces, partition_mode) = if let Some(trace) = trace.as_ref() {
        let dir = stage.join("native");
        private_directory(&dir).map_err(|e| e.to_string())?;
        write_trace(&dir, &mesh, trace)?;
        (&trace.vertices, &trace.faces, "white_topology")
    } else {
        (&mesh.vertices, &mesh.faces, "white_only")
    };
    check_editor_budget(vertices.len(), faces.len())?;
    let dir = stage.join("white");
    private_directory(&dir).map_err(|e| e.to_string())?;
    write_mesh_buffers(
        &dir,
        vertices,
        faces,
        std::iter::repeat(1).take(faces.len()),
    )?;
    write_json(
        &stage.join("white.json"),
        &json!({
            "formatVersion": FORMAT_VERSION, "partitionMode": partition_mode,
            "vertexCount": vertices.len(), "faceCount": faces.len(),
        }),
    )?;
    let mut result = receipt("prepare-white", vertices.len(), faces.len());
    result["partitionMode"] = partition_mode.into();
    Ok(result)
}

fn export_review(
    geometry: &Path,
    labels: &Path,
    metadata: &Path,
    stage: &Path,
) -> Result<Value, String> {
    let geometry: ReviewGeometry = read_json(geometry, MAX_GEOMETRY_JSON)?;
    let labels: ReviewLabels = read_json(labels, MAX_LABELS_JSON)?;
    let metadata: ReviewMetadata = read_json(metadata, MAX_METADATA_JSON)?;
    let mesh = build_review_mesh(geometry, labels.0, metadata)?;
    let opened = write_checked_review(&mesh, &stage.join("project.3mf"))?;
    write_json(&stage.join("readback.json"), &review_readback(&opened))?;
    Ok(receipt(
        "export-review",
        opened.mesh.vertices.len(),
        opened.mesh.faces.len(),
    ))
}

fn readback_review(input: &Path, plate: usize, stage: &Path) -> Result<Value, String> {
    if file_extension(input)? != "3mf" {
        return Err("Expected a CYM engineering 3MF".into());
    }
    let opened = read_review(input, plate)?;
    let mesh = &opened.mesh;
    write_mesh_buffers(
        stage,
        &mesh.vertices,
        &mesh.faces,
        mesh.segment_labels.iter().copied(),
    )?;
    write_json(&stage.join("readback.json"), &review_readback(&opened))?;
    Ok(receipt(
        "readback-review",
        mesh.vertices.len(),
        mesh.faces.len(),
    ))
}

fn private_directory(path: &Path) -> io::Result<()> {
    let mut builder = DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(path)
}

fn install_outputs(
    stage: &Path,
    output: &Path,
    created: &mut Vec<(PathBuf, bool)>,
) -> io::Result<()> {
    private_directory(output)?;
    created.push((output.to_owned(), true));
    let mut entries: Vec<_> = fs::read_dir(stage)?.collect::<io::Result<_>>()?;
    entries.sort_unstable_by_key(|item| {
        let name = item.file_name();
        (
            matches!(name.to_str(), Some("readback.json" | "white.json")),
            name,
        )
    });
    for entry in entries {
        let from = entry.path();
        let to = output.join(entry.file_name());
        let kind = entry.file_type()?;
        if kind.is_dir() {
            install_outputs(&from, &to, created)?;
        } else if kind.is_file() {
            if fs::hard_link(&from, &to).is_ok() {
                created.push((to, false));
            } else {
                let mut destination = OpenOptions::new().write(true).create_new(true).open(&to)?;
                created.push((to, false));
                io::copy(&mut File::open(from)?, &mut destination)?;
                destination.sync_all()?;
            }
        } else {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Unexpected staged output",
            ));
        }
    }
    Ok(())
}

fn execute(command: Command) -> Result<Value, String> {
    let output = match &command {
        Command::Prepare { output, .. }
        | Command::Export { output, .. }
        | Command::Readback { output, .. }
        | Command::FuseWhite { output, .. } => output,
    };
    if output.file_name().is_none() {
        return Err("Choose a new output directory".into());
    }
    match output.symlink_metadata() {
        Ok(_) => return Err("Output directory already exists".into()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.to_string()),
    }
    let parent = output
        .parent()
        .filter(|dir| !dir.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    if let Command::FuseWhite { input, .. } = &command {
        return fuse_white::execute(input, parent, output);
    }
    let stage = tempfile::Builder::new()
        .prefix(".cym-native-")
        .tempdir_in(parent)
        .map_err(|e| format!("Could not create a private staging directory: {e}"))?;
    let result = match &command {
        Command::Prepare { input, plate, .. } => prepare_white(input, *plate, stage.path()),
        Command::Export {
            geometry,
            labels,
            metadata,
            ..
        } => export_review(geometry, labels, metadata, stage.path()),
        Command::Readback { input, plate, .. } => readback_review(input, *plate, stage.path()),
        Command::FuseWhite { .. } => unreachable!("handled before legacy publication"),
    }?;
    let mut created = Vec::new();
    if let Err(error) = install_outputs(stage.path(), output, &mut created) {
        for (path, directory) in created.into_iter().rev() {
            let _ = if directory {
                fs::remove_dir(path)
            } else {
                fs::remove_file(path)
            };
        }
        return Err(format!("Could not publish completed output: {error}"));
    }
    Ok(result)
}

fn print_json(value: &Value) -> Result<(), String> {
    let mut stdout = io::stdout().lock();
    serde_json::to_writer(&mut stdout, value).map_err(|e| e.to_string())?;
    writeln!(stdout).map_err(|e| e.to_string())
}

pub fn run() -> ExitCode {
    let _ = env_logger::try_init();
    let arguments: Vec<_> = env::args_os().skip(1).collect();
    let result = match arguments.as_slice() {
        [flag] if flag == "--version" => {
            println!("cym-native {}", env!("CARGO_PKG_VERSION"));
            return ExitCode::SUCCESS;
        }
        [flag] if flag == "--help" || flag == "-h" => {
            print!("{USAGE}");
            return ExitCode::SUCCESS;
        }
        [flag] if flag == "--protocol" => Ok(json!({
            "protocolVersion": PROTOCOL_VERSION, "version": env!("CARGO_PKG_VERSION"),
            "operations": OPERATIONS,
            "capabilities": {"fuseWhite": true},
        })),
        _ => {
            let command = match parse(arguments.into_iter()) {
                Ok(command) => command,
                Err(error) => {
                    eprintln!("cym-native: {error}\n{USAGE}");
                    return ExitCode::from(2);
                }
            };
            execute(command)
        }
    };
    match result.and_then(|receipt| print_json(&receipt)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("cym-native: {error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_fuse_white_paths_and_rejects_non_white_options() {
        let parse_args = |args: &[&str]| parse(args.iter().map(OsString::from));
        assert!(matches!(
            parse_args(&["fuse-white", "--input", "white path", "--out", "new dir"]),
            Ok(Command::FuseWhite { input, output })
                if input == Path::new("white path") && output == Path::new("new dir")
        ));
        assert!(parse_args(&["fuse-white", "--input", "white"]).is_err());
        assert!(parse_args(&[
            "fuse-white", "--input", "white", "--out", "new", "--plate", "0"
        ])
        .is_err());
    }

    fn review_inputs(root: &Path) -> (PathBuf, PathBuf, PathBuf) {
        let geometry = root.join("geometry.json");
        let labels = root.join("labels.json");
        let metadata = root.join("metadata.json");
        write_json(
            &geometry,
            &json!({
                "vertices": [[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [0., 0., 1.]],
                "faces": [[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]],
            }),
        )
        .unwrap();
        write_json(&labels, &json!([1, 2, 3, 3])).unwrap();
        write_json(
            &metadata,
            &json!({
                "names": ["A", "B", "C"],
                "paintGroups": [{"name": "Body", "members": [1, 2]}],
                "paintFamilies": [{"name": "Trim", "members": [1, 3]}],
            }),
        )
        .unwrap();
        (geometry, labels, metadata)
    }

    #[test]
    fn publishes_new_engineering_reviews_only_after_verified_readback() {
        let scratch = tempfile::tempdir().unwrap();
        let (geometry, labels, metadata) = review_inputs(scratch.path());
        let output = scratch.path().join("review");
        let command = || Command::Export {
            geometry: geometry.clone(),
            labels: labels.clone(),
            metadata: metadata.clone(),
            output: output.clone(),
        };
        let result = execute(command()).unwrap();
        assert_eq!(result["faceCount"], 4);
        assert!(execute(command()).unwrap_err().contains("already exists"));
        let readback = scratch.path().join("readback");
        execute(Command::Readback {
            input: output.join("project.3mf"),
            plate: 0,
            output: readback.clone(),
        })
        .unwrap();
        assert_eq!(
            fs::read(output.join("readback.json")).unwrap(),
            fs::read(readback.join("readback.json")).unwrap()
        );
        let labels: Vec<u8> = [1u32, 2, 3, 3]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect();
        assert_eq!(fs::read(readback.join("labels")).unwrap(), labels);
    }

    #[test]
    fn rejects_malformed_project_input_without_publishing_output() {
        let scratch = tempfile::tempdir().unwrap();
        let (geometry, labels, metadata) = review_inputs(scratch.path());
        write_json(&labels, &json!([1, 2])).unwrap();
        let original = fs::read(&geometry).unwrap();
        let out = scratch.path().join("export");
        let rejected = execute(Command::Export {
            geometry: geometry.clone(),
            labels,
            metadata,
            output: out.clone(),
        })
        .unwrap_err();
        assert!(rejected.contains("one label per face"));
        assert!(!out.exists());
        assert_eq!(fs::read(&geometry).unwrap(), original);
    }
}
