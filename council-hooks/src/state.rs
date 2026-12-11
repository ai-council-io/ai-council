//! Per-session and per-project state directories, laid out as `common.sh` lays them out
//! (`hook_session_dir`, `hook_project_state_dir`), so a bash hook and the program share them.
//!
//! What it does not do: on Windows the root is not made private (no ACL is set) — `chmod 700`
//! has no counterpart there until HK-4.1.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::SystemTime;

/// What sessions of one project share (rule 3 of the per-session state convention).
pub const PROJECTS_DIR: &str = "_projects";
/// The one bucket for a payload with no usable session id — only a synthetic caller sends one.
pub const NO_SESSION: &str = "nosession";
/// Where a closed session's unsent delivery reports wait for the next session's sender to adopt them.
pub const RENDER_OUTBOX: &str = "orphaned-render-outbox";
/// Where a detached sender's file waits until it is sent: beside the sessions and not in one, so the
/// hook that drops a session's state at its end cannot take what is still on its way out.
pub const SPOOL_DIR: &str = "_sending";
/// Where a hook files a body for the telemetry hook to send with the session's next event.
pub const EVENT_OUTBOX: &str = "hook-event-outbox";
/// Where a dropped session's filed bodies wait for the next telemetry send, whichever session's.
pub const ORPHANED_EVENTS: &str = "_orphaned-hook-events";
/// The telemetry hook writes this inside a session's directory once that session's events went to
/// Council: the sweep of abandoned sessions (`purge`) files an end only for a session Council saw,
/// because an agent that hands a hook no `SessionEnd` leaves the sweep the only witness of it.
pub const TELEMETRY_REPORTED: &str = "telemetry-reported";

/// `_hook_is_session_name`: one path segment, and not one of the hooks' own places.
pub fn is_session_name(id: &str) -> bool {
    let one_segment = !(id.is_empty() || id == "." || id == ".." || has_separator(id));
    one_segment && !id.starts_with('_') && id != RENDER_OUTBOX
}

fn has_separator(id: &str) -> bool {
    id.contains('/') || (cfg!(windows) && id.contains('\\'))
}

/// The directory of one session. An id that is not a session name gets the shared bucket an
/// absent id gets — never a sanitised lookalike that two malformed ids would quietly share.
pub fn session_dir(root: &Path, id: &str) -> PathBuf {
    root.join(if is_session_name(id) { id } else { NO_SESSION })
}

pub fn project_state_dir(root: &Path) -> PathBuf {
    root.join(PROJECTS_DIR)
}

/// The project's list of files changed since its last analysis, in the shared directory `projects`:
/// the reanalyze hook appends to it, the finish-analysis hook reads and clears it.
pub fn project_changed_file(projects: &Path, project_id: &str) -> PathBuf {
    projects.join(format!("changed-{project_id}"))
}

/// What `hook_session_dir` does besides naming the directory: create it, keep the root private
/// and refresh the directory's mtime, which the stale-session sweep keys on.
pub fn ensure_session_dir(root: &Path, id: &str) -> io::Result<PathBuf> {
    let dir = session_dir(root, id);
    fs::create_dir_all(&dir)?;
    make_private(root);
    touch_dir(&dir);
    Ok(dir)
}

pub fn ensure_project_state_dir(root: &Path) -> io::Result<PathBuf> {
    let dir = project_state_dir(root);
    if !dir.is_dir() {
        fs::create_dir_all(&dir)?;
        make_private(root);
    }
    Ok(dir)
}

pub fn ensure_spool_dir(root: &Path) -> io::Result<PathBuf> {
    let dir = root.join(SPOOL_DIR);
    if !dir.is_dir() {
        fs::create_dir_all(&dir)?;
        make_private(root);
    }
    Ok(dir)
}

#[cfg(unix)]
fn make_private(root: &Path) {
    use std::os::unix::fs::PermissionsExt;
    // Best effort, as `chmod 700 … 2>/dev/null` is: a root another user owns stays as it is.
    let _ = fs::set_permissions(root, fs::Permissions::from_mode(0o700));
}

#[cfg(windows)]
fn make_private(_root: &Path) {}

#[cfg(unix)]
fn touch_dir(dir: &Path) {
    if let Ok(handle) = fs::File::open(dir) {
        let _ = handle.set_modified(SystemTime::now());
    }
}

#[cfg(windows)]
fn touch_dir(dir: &Path) {
    use std::os::windows::fs::OpenOptionsExt;
    const FILE_WRITE_ATTRIBUTES: u32 = 0x100;
    const FILE_FLAG_BACKUP_SEMANTICS: u32 = 0x0200_0000;
    let opened = fs::OpenOptions::new()
        .access_mode(FILE_WRITE_ATTRIBUTES)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS)
        .open(dir);
    if let Ok(handle) = opened {
        let _ = handle.set_modified(SystemTime::now());
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_session_name_is_one_segment_and_not_a_hooks_place() {
        for id in ["s-1", "abc", "with space", "дом"] {
            assert!(is_session_name(id), "{id} is a session name");
        }
        for id in [
            "",
            ".",
            "..",
            "a/b",
            "_projects",
            "_x",
            "orphaned-render-outbox",
        ] {
            assert!(!is_session_name(id), "{id:?} is not a session name");
        }
    }

    #[test]
    fn a_malformed_id_gets_the_bucket_an_absent_one_gets() {
        let root = Path::new("/r");
        assert_eq!(session_dir(root, "a/b"), session_dir(root, ""));
        assert_eq!(session_dir(root, ""), root.join(NO_SESSION));
        assert_eq!(session_dir(root, "s-1"), root.join("s-1"));
    }

    #[cfg(unix)]
    #[test]
    fn the_root_is_made_private_and_the_session_dir_exists() {
        use std::os::unix::fs::PermissionsExt;
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().join("root");
        let dir = ensure_session_dir(&root, "s-1").unwrap();
        assert!(dir.is_dir());
        let mode = fs::metadata(&root).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o700);
    }
}
