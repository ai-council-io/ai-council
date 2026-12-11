//! The context hook's per-file throttle, as `context.sh` keeps it: `<window>/seen/<key>`, the key the
//! first 32 hex digits of SHA-256 of `<project id>:<path relative to the checkout>`. A file touched
//! less than a minute ago means this reader was just given that file's context: the skip exists for
//! a read followed a moment later by an edit of the same file. Keyed by the FILE and the window (so
//! the agent): a directory or a session key silenced deliveries that had never been made
//! (`knowledge/decision/f596aa076e044fc59a29f8817dde971a`).
//!
//! What it does not do: hold off a repeated RULE — the rule ledger does that, with its own key.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::reanalysis::{digest_of, touched_within};

const RECENT: Duration = Duration::from_secs(60);

/// `DEDUP_KEY`: also the name of the file's queue item, `context-<key>`.
pub fn key(project_id: &str, relative: &str) -> String {
    digest_of(&format!("{project_id}:{relative}"), 32)
}

fn mark_file(window: &Path, key: &str) -> PathBuf {
    window.join("seen").join(key)
}

/// `[ -f "$DEDUP_FILE" ] && [ "$(find "$DEDUP_FILE" -mmin -1)" ]`.
pub fn recently(window: &Path, key: &str) -> bool {
    let file = mark_file(window, key);
    file.is_file() && touched_within(&file, RECENT)
}

/// `touch "$DEDUP_FILE"`: the context was handed over, inline or queued whole.
pub fn mark(window: &Path, key: &str) {
    let file = mark_file(window, key);
    if let Some(dir) = file.parent() {
        let _ = fs::create_dir_all(dir);
    }
    let _ = fs::File::create(&file);
}
