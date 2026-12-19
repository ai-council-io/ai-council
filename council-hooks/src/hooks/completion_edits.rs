//! Paths reported by a session's post-tool events. The checkpoint uses these as evidence of
//! writes, then checks Git for work still in the tree. Shell writes that the existing parser
//! cannot name and tools that send no post-tool event cannot supply that evidence.

use std::fs;
use std::path::{Component, Path, PathBuf};

use crate::{reanalysis::digest_of, state};

const DIRECTORY: &str = "completion-edits";

pub(super) fn record(
    root: &Path,
    session: &str,
    cwd: &Path,
    paths: &[String],
) -> std::io::Result<()> {
    if paths.is_empty() || !state::is_session_name(session) {
        return Ok(());
    }
    let dir = state::ensure_session_dir(root, session)?.join(DIRECTORY);
    fs::create_dir_all(&dir)?;
    for path in paths.iter().filter(|path| !path.is_empty()) {
        let path = cwd.join(path);
        fs::File::create(dir.join(key(&resolve_parent(&path))))?;
    }
    Ok(())
}

pub(super) fn directory(root: &Path, session: &str) -> PathBuf {
    state::session_dir(root, session).join(DIRECTORY)
}

pub(super) fn contains(dir: &Path, path: &Path) -> bool {
    dir.join(key(path)).is_file()
}

/// Follow checkout aliases but keep the name of the file itself, including a symlink or deletion.
fn resolve_parent(path: &Path) -> PathBuf {
    let Some((parent, name)) = path.parent().zip(path.file_name()) else {
        return path.to_owned();
    };
    match parent.canonicalize() {
        Ok(parent) => parent.join(name),
        Err(_) => path.to_owned(),
    }
}

fn key(path: &Path) -> String {
    let mut normalized = PathBuf::new();
    for part in path.components() {
        match part {
            Component::ParentDir => {
                normalized.pop();
            }
            _ => normalized.push(part.as_os_str()),
        }
    }
    digest_of(&normalized.to_string_lossy(), 64)
}
