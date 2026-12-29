//! Resolve the CLI without starting a login shell or changing the user's PATH.
use std::path::{Path, PathBuf};

pub(super) fn command(value: Option<&str>) -> Result<PathBuf, String> {
    let value = value
        .map(str::trim)
        .filter(|v| !v.is_empty())
        .unwrap_or("codex");
    if value.encode_utf16().count() > 512 || value.contains('\0') {
        return Err("Enter a valid Codex command path.".into());
    }
    if value != "codex" && !(cfg!(windows) && value.eq_ignore_ascii_case("codex.exe")) {
        let path = PathBuf::from(value);
        return Ok(native_sibling(&path).unwrap_or(path));
    }

    let mut dirs = Vec::new();
    if let Some(home) = std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" }) {
        let home = PathBuf::from(home);
        dirs.extend([home.join(".local/bin"), home.join("bin")]);
    }
    #[cfg(windows)]
    if let Some(appdata) = std::env::var_os("APPDATA") {
        dirs.push(PathBuf::from(appdata).join("npm"));
    }
    #[cfg(unix)]
    dirs.extend([
        PathBuf::from("/opt/homebrew/bin"),
        PathBuf::from("/usr/local/bin"),
    ]);
    if let Some(path) = std::env::var_os("PATH") {
        dirs.extend(std::env::split_paths(&path));
    }
    let binary = if cfg!(windows) { "codex.exe" } else { "codex" };
    for dir in dirs.iter().filter(|d| d.is_absolute()) {
        let path = dir.join(binary);
        if path.is_file() {
            return Ok(native_sibling(&path).unwrap_or(path));
        }
        #[cfg(windows)]
        if let Some(path) = native_sibling(&dir.join("node_modules/@openai/codex/bin/codex.js")) {
            return Ok(path);
        }
    }
    Err("Cannot find Codex. Enter the full path to the Codex CLI executable.".into())
}

// Finder may omit node from PATH. Use the matching binary in this npm installation only.
fn native_sibling(path: &Path) -> Option<PathBuf> {
    let js = path.canonicalize().ok()?;
    if !js.ends_with("@openai/codex/bin/codex.js") {
        return None;
    }
    let package = js.parent()?.parent()?;
    let (platform, abi) = match std::env::consts::OS {
        "macos" => ("darwin", "apple-darwin"),
        "linux" => ("linux", "unknown-linux-musl"),
        "windows" => ("win32", "pc-windows-msvc"),
        _ => return None,
    };
    let arch = std::env::consts::ARCH;
    let cpu = match arch {
        "x86_64" => "x64",
        "aarch64" => "arm64",
        _ => return None,
    };
    let variant = format!("codex-{platform}-{cpu}");
    let target = format!(
        "vendor/{arch}-{abi}/bin/codex{}",
        std::env::consts::EXE_SUFFIX
    );
    [
        package.join("node_modules/@openai").join(&variant),
        package.parent()?.join(&variant),
        package.to_owned(),
    ]
    .into_iter()
    .map(|folder| folder.join(&target))
    .find(|candidate| candidate.is_file())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn respects_explicit_paths_and_does_not_invent_a_vendor_binary() {
        let root = tempfile::tempdir().unwrap();
        let js = root.path().join("node_modules/@openai/codex/bin/codex.js");
        std::fs::create_dir_all(js.parent().unwrap()).unwrap();
        std::fs::write(&js, "fixture").unwrap();
        assert_eq!(command(js.to_str()).unwrap(), js);
        assert!(command(Some(&"x".repeat(513))).is_err());
        assert!(command(Some("not\0valid")).is_err());
        assert!(command(Some(&"图".repeat(256))).is_ok());
    }

    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    #[test]
    fn handles_npm_link_without_a_shell_or_node_in_the_path() {
        let root = tempfile::tempdir().unwrap();
        let pkg = root
            .path()
            .join("application support/node_modules/@openai/codex");
        let js = pkg.join("bin/codex.js");
        let native = pkg
            .join("node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex");
        for file in [&js, &native] {
            std::fs::create_dir_all(file.parent().unwrap()).unwrap();
            std::fs::write(file, "fixture").unwrap();
        }
        let link = root.path().join("codex");
        std::os::unix::fs::symlink(&js, &link).unwrap();
        assert_eq!(
            command(link.to_str()).unwrap(),
            native.canonicalize().unwrap()
        );
    }
}
