//! File operations the install steps share: a file replaced by a rename (a hook reading it meets the
//! old file or the new one, never half), a path taken out whatever it is, scripts made executable.

use std::fs;
use std::io;
use std::path::Path;

use serde_json::Value;

/// `text` into `path` through a temporary file beside it and one rename.
pub fn write_replacing(path: &Path, text: &[u8]) -> Result<(), String> {
    let partial = partial_of(path);
    let written = fs::write(&partial, text).and_then(|()| fs::rename(&partial, path));
    written.map_err(|error| {
        let _ = fs::remove_file(&partial);
        format!("could not write {}: {error}", path.display())
    })
}

/// `write_replacing`, readable only by the owner — for the key.
pub fn write_private(path: &Path, text: &[u8]) -> Result<(), String> {
    let partial = partial_of(path);
    let written = private_file(&partial, text).and_then(|()| fs::rename(&partial, path));
    written.map_err(|error| {
        let _ = fs::remove_file(&partial);
        format!("could not write {}: {error}", path.display())
    })
}

fn partial_of(path: &Path) -> std::path::PathBuf {
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(format!(".{}", std::process::id()));
    path.with_file_name(name)
}

#[cfg(unix)]
fn private_file(path: &Path, text: &[u8]) -> io::Result<()> {
    use std::io::Write;
    use std::os::unix::fs::OpenOptionsExt;
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(path)?;
    file.write_all(text)
}

/// On Windows the file takes the ACL of the hooks root, which is the person's profile.
#[cfg(not(unix))]
fn private_file(path: &Path, text: &[u8]) -> io::Result<()> {
    fs::write(path, text)
}

/// A JSON document as `json.dump(..., indent=2)` followed by a newline wrote it.
pub fn pretty(doc: &Value) -> Vec<u8> {
    let mut text = serde_json::to_string_pretty(doc).unwrap_or_default();
    text.push('\n');
    text.into_bytes()
}

/// `rm -rf path`: a directory with what is in it, a file, or a link (never what it points at).
pub fn remove_any(path: &Path) -> Result<(), String> {
    let removed = match fs::symlink_metadata(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(error) => Err(error),
        Ok(meta) if meta.is_dir() => fs::remove_dir_all(path),
        Ok(_) => fs::remove_file(path).or_else(|_| fs::remove_dir(path)),
    };
    removed.map_err(|error| format!("could not remove {}: {error}", path.display()))
}

/// `chmod +x dir/*.sh`: the package's shell scripts stay executable whatever the archive carried.
#[cfg(unix)]
pub fn make_scripts_executable(dir: &Path) {
    use std::os::unix::fs::PermissionsExt;
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for path in entries.flatten().map(|entry| entry.path()) {
        if path.extension().is_some_and(|ext| ext == "sh") {
            if let Ok(meta) = fs::metadata(&path) {
                let mode = meta.permissions().mode() | 0o111;
                let _ = fs::set_permissions(&path, fs::Permissions::from_mode(mode));
            }
        }
    }
}

#[cfg(not(unix))]
pub fn make_scripts_executable(_dir: &Path) {}

/// A link at `link` to the directory `target` — a junction on Windows (`links.rs`).
pub fn link_dir(target: &Path, link: &Path) -> Result<(), String> {
    super::links::dir(target, link).map_err(|error| {
        format!(
            "could not link {} to {}: {error}",
            link.display(),
            target.display()
        )
    })
}

/// What a piece leaves of a settings file once its own is out: `text` written, or — when `text`
/// holds nothing (`holds_nothing`) — the file taken out, as an agent reads a missing settings file
/// the way it reads an empty one; whether the file was taken out.
///
/// What it does not know: whether the person had that empty file before the install. A blank
/// file or a bare `{}` of theirs that Council wrote into goes too — the agent reads no file as it
/// read that one, and an agent that reads only the first file of several there is (CodeBuddy's
/// MCP files) reads the person's next file again only once the empty one is gone.
pub fn write_or_take_out(path: &Path, text: &str, private: bool) -> Result<bool, String> {
    if !holds_nothing(text) {
        return write_keeping_mode(path, text, private).map(|()| false);
    }
    match fs::remove_file(path) {
        Err(error) if error.kind() != io::ErrorKind::NotFound => {
            Err(format!("could not take out {}: {error}", path.display()))
        }
        _ => Ok(true),
    }
}

/// Blank, or an empty JSON object with nothing else around it — not even a comment.
pub fn holds_nothing(text: &str) -> bool {
    let bare: String = text.chars().filter(|c| !c.is_whitespace()).collect();
    bare.is_empty() || bare == "{}"
}

/// `text` into `path` by one rename, keeping the old file's mode — or, for a file that holds the
/// key (`private`), only its owner's bits of it; a new file is `0600` when private, `0644` otherwise.
/// Its directory is made when it is not there.
pub fn write_keeping_mode(path: &Path, text: &str, private: bool) -> Result<(), String> {
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir)
            .map_err(|error| format!("could not create {}: {error}", dir.display()))?;
    }
    let partial = partial_of(path);
    let written = fs::write(&partial, text)
        .and_then(|()| set_mode_like(&partial, path, private))
        .and_then(|()| fs::rename(&partial, path));
    written.map_err(|error| {
        let _ = fs::remove_file(&partial);
        format!("could not write {}: {error}", path.display())
    })
}

#[cfg(unix)]
fn set_mode_like(partial: &Path, old: &Path, private: bool) -> io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    let mode = match fs::metadata(old) {
        Ok(meta) => meta.permissions().mode() & 0o777,
        Err(_) if private => 0o600,
        Err(_) => 0o644,
    };
    let mode = if private { mode & 0o700 } else { mode };
    fs::set_permissions(partial, fs::Permissions::from_mode(mode))
}

/// On Windows the file takes the ACL of its directory, which is the person's profile.
#[cfg(not(unix))]
fn set_mode_like(_partial: &Path, _old: &Path, _private: bool) -> io::Result<()> {
    Ok(())
}
