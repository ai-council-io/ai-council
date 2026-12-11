//! Dropping session state, as `hook_purge_session_state` did: one session's directory when that
//! session ends, and every session directory untouched for two hours. Neither may lose a delivery
//! report: the outbox and the batches a sender has claimed (`render-sending-*`) move to
//! `orphaned-render-outbox/<session>-<name>` first, where the next session's sender adopts them,
//! and a directory any report of which did not move is left in place. Nor a body another hook filed
//! for the telemetry hook (`state::EVENT_OUTBOX`): it moves to `state::ORPHANED_EVENTS`, which the
//! next telemetry send carries, whichever session sends it.
//!
//! Only names that are sessions are touched (`state::is_session_name`): `_projects`, the rescue
//! directory itself and anything that is not one path segment are never removed. What sessions
//! share per project stays, except the re-analysis marks, which expire after the same two hours, as
//! does a file in the spool (`state::SPOOL_DIR`) that its detached sender never took out.
//!
//! A session Council reported (its directory carries `state::TELEMETRY_REPORTED`) also leaves an
//! end: dropping it files `session_end` with `how: "swept"` in `state::ORPHANED_EVENTS`, timed by its
//! last touch, and the next telemetry send of any session carries it. That is the only witness an
//! agent that hands a hook no `SessionEnd` gives Council — the end is learned late, never not at
//! all. A session that was never reported leaves nothing: Council does not claim an end it never saw
//! a start of.
//!
//! What it does not do: tell a session that is alive from one that is merely quiet — a session
//! untouched for two hours is taken as abandoned, which `state::ensure_session_dir` keeps true by
//! refreshing the directory's mtime on every hook that uses it.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use crate::state;

/// How long a session's directory may stay untouched before it counts as abandoned (`-mmin +120`).
pub const ABANDONED_AFTER: Duration = Duration::from_secs(120 * 60);

const OUTBOX: &str = "render-outbox";
const SENDING: &str = "render-sending-";
const REANALYZE_SEEN: &str = "reanalyze-seen";

/// What one sweep did, for the hook's log.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Swept {
    pub removed: usize,
    pub kept_for_reports: usize,
    /// Ends filed for the next telemetry send, of sessions that were reported.
    pub ended: usize,
}

/// Drop the state of the session `id`, its reports rescued first. Not a session name — nothing.
/// True when the directory is gone or was never there.
pub fn purge_session(root: &Path, id: &str) -> bool {
    if !state::is_session_name(id) {
        return false;
    }
    let dir = root.join(id);
    if !dir.exists() {
        return true;
    }
    rescue_and_remove(root, &dir, id)
}

/// Sweep every session directory untouched for `ABANDONED_AFTER`, then the expired re-analysis marks.
pub fn sweep_abandoned(root: &Path) -> Swept {
    let mut swept = Swept::default();
    for dir in subdirs(root) {
        let name = file_name(&dir);
        if !state::is_session_name(&name) || !older_than(&dir, ABANDONED_AFTER) {
            continue;
        }
        let reported = reported(&dir);
        let touched = touched_ms(&dir);
        if rescue_and_remove(root, &dir, &name) {
            if reported && file_session_end(root, &name, touched) {
                swept.ended += 1;
            }
            swept.removed += 1;
        } else {
            swept.kept_for_reports += 1;
        }
    }
    // `hook_reanalyze_seen_dir` makes the projects directory when it names it; so does this.
    if let Ok(projects) = state::ensure_project_state_dir(root) {
        expire_old_files(&projects.join(REANALYZE_SEEN));
    }
    expire_old_files(&root.join(state::SPOOL_DIR));
    swept
}

/// Whether this session's events went to Council (`state::TELEMETRY_REPORTED`).
fn reported(dir: &Path) -> bool {
    dir.join(state::TELEMETRY_REPORTED).is_file()
}

/// The session's last touch in milliseconds, timed as `agent-telemetry` times its own events; 0
/// when the directory's time cannot be read.
fn touched_ms(dir: &Path) -> u128 {
    fs::symlink_metadata(dir)
        .and_then(|meta| meta.modified())
        .ok()
        .and_then(|time| time.duration_since(SystemTime::UNIX_EPOCH).ok())
        .map_or(0, |elapsed| elapsed.as_millis())
}

/// One `session_end` body, in the shape `agent-telemetry` sends its own, filed where the next
/// telemetry send of any session picks it up; false when it could not be filed.
fn file_session_end(root: &Path, id: &str, occurred_at_ms: u128) -> bool {
    let dir = root.join(state::ORPHANED_EVENTS);
    let body = format!(
        r#"{{"session_id":{},"event_type":"session_end","occurred_at_ms":{occurred_at_ms},"payload":{{"how":"swept"}}}}"#,
        serde_json::Value::from(id)
    );
    fs::create_dir_all(&dir).is_ok()
        && fs::write(
            dir.join(format!("{id}-session-end.json")),
            format!("{body}\n"),
        )
        .is_ok()
}

fn rescue_and_remove(root: &Path, dir: &Path, id: &str) -> bool {
    if !rescue_reports(root, dir, id) {
        return false;
    }
    fs::remove_dir_all(dir).is_ok()
}

/// Every report and filed body of the session moved to its rescue directory; false if any did not.
fn rescue_reports(root: &Path, dir: &Path, id: &str) -> bool {
    let mut all_moved = true;
    for (report, rescue) in reports(dir) {
        let rescued = root.join(rescue);
        let _ = fs::create_dir_all(&rescued);
        let target = rescued.join(format!("{id}-{}", file_name(&report)));
        all_moved &= fs::rename(&report, target).is_ok();
    }
    all_moved
}

/// `render-outbox/*.json`, `render-sending-*/*.json` and `hook-event-outbox/*.json` of one session
/// directory, each with the directory it is rescued to.
fn reports(dir: &Path) -> Vec<(PathBuf, &'static str)> {
    let mut found: Vec<(PathBuf, &'static str)> = subdirs(dir)
        .into_iter()
        .filter_map(|holder| rescue_of(&file_name(&holder)).map(|rescue| (holder, rescue)))
        .flat_map(|(holder, rescue)| entries(&holder).into_iter().map(move |p| (p, rescue)))
        .filter(|(path, _)| path.is_file() && path.extension().is_some_and(|ext| ext == "json"))
        .collect();
    found.sort();
    found
}

fn rescue_of(holder: &str) -> Option<&'static str> {
    if holder == OUTBOX || holder.starts_with(SENDING) {
        Some(state::RENDER_OUTBOX)
    } else if holder == state::EVENT_OUTBOX {
        Some(state::ORPHANED_EVENTS)
    } else {
        None
    }
}

/// Files older than the same two hours: re-analysis marks, and a spooled file whose sender died.
fn expire_old_files(dir: &Path) {
    for mark in entries(dir) {
        if mark.is_file() && older_than(&mark, ABANDONED_AFTER) {
            let _ = fs::remove_file(mark);
        }
    }
}

/// Modified longer than `age` ago. A time that cannot be read, or one in the future, is not old.
fn older_than(path: &Path, age: Duration) -> bool {
    let modified = fs::symlink_metadata(path).and_then(|m| m.modified()).ok();
    let elapsed = modified.and_then(|t| SystemTime::now().duration_since(t).ok());
    elapsed.is_some_and(|elapsed| elapsed > age)
}

/// Directories only, never a link to one: a sweep must not follow a link out of the root.
fn subdirs(dir: &Path) -> Vec<PathBuf> {
    entries(dir)
        .into_iter()
        .filter(|path| fs::symlink_metadata(path).is_ok_and(|m| m.is_dir()))
        .collect()
}

fn entries(dir: &Path) -> Vec<PathBuf> {
    fs::read_dir(dir)
        .map(|it| it.flatten().map(|entry| entry.path()).collect())
        .unwrap_or_default()
}

fn file_name(path: &Path) -> String {
    path.file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_default()
}
