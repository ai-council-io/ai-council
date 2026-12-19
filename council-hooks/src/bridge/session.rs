//! Which session the client is in right now, and which working tree it was started in — what the
//! bridge names on every request.
//!
//! For Codex tool calls that carry a thread ID, the request names its session. Multiple Codex
//! threads can share the same process, so the PID's marker cannot disambiguate their requests.
//! Other requests use the marker the SessionStart hook rewrites on every transition
//! (`council-hooks session-marker`), keyed by the client's pid: this process's own environment holds a
//! stale id after `/clear` and an invented per-run id under `--continue` (measured 2026-09-08). The
//! marker is re-read whenever its mtime changes, so a `/clear` is picked up on the next call.
//!
//! Whose pid: the bridge's parent's, or — where the parent has no marker — the nearest of the parent's
//! ancestors that run the same program (`process::kin`): some agents start their MCP servers from a
//! helper process of their own, while their hooks mark the agent's process (HK-7.43). The candidates
//! are fixed when the bridge starts; which of them holds a marker is asked on every call, since the
//! bridge connects before the session's start hooks run.
//!
//! The marker carries the client's start signature (`process::start_signature`), because pids are
//! reused: a marker of a previous tenant of the pid is refused, while a signature of another source,
//! or none, cannot be compared and is used as `hook-unverified`.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{LazyLock, Mutex};
use std::time::SystemTime;

use regex_lite::Regex;
use serde_json::Value;

use crate::env::Env;
use crate::git_facts;
use crate::places::{self, SESSION_MARKER_DIR};

pub const CODEX_CLIENT: &str = "codex-mcp-client";

static THREAD_ID: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\A[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\z").expect("Codex thread UUID")
});

pub fn codex_thread_id(message: &Value) -> Option<&str> {
    let id = message.pointer("/params/_meta/threadId")?.as_str()?;
    THREAD_ID.is_match(id).then_some(id)
}

/// A process whose marker may name the client's session: where its marker lies, and the start
/// signature of the process now holding that pid.
pub struct Candidate {
    pub marker: PathBuf,
    pub signature: String,
}

/// A marker as last read: its mtime, then its two lines (the session id, the start signature).
type Read = (Option<SystemTime>, (String, String));

/// Answers which session the client is in, per request.
pub struct SessionNamer {
    candidates: Vec<Candidate>,
    cached: Mutex<Vec<Read>>,
}

impl SessionNamer {
    /// `candidates` nearest first: the first whose marker is there and is its own names the session.
    pub fn new(candidates: Vec<Candidate>) -> Self {
        let cached = vec![(None, (String::new(), String::new())); candidates.len()];
        Self {
            candidates,
            cached: Mutex::new(cached),
        }
    }

    /// `(session_id, source)`: `hook`, `hook-unverified`, or `("", "none")` when nobody can say.
    pub fn current(&self) -> (String, &'static str) {
        for (index, candidate) in self.candidates.iter().enumerate() {
            let (value, signature) = self.read_marker(index, &candidate.marker);
            if value.is_empty() {
                continue;
            }
            if let Some(source) = verdict(&signature, &candidate.signature) {
                return (value, source);
            }
        }
        (String::new(), "none")
    }

    fn read_marker(&self, index: usize, path: &Path) -> (String, String) {
        let Ok(mtime) = fs::metadata(path).and_then(|meta| meta.modified()) else {
            return (String::new(), String::new());
        };
        let mut cached = self
            .cached
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        if cached[index].0 == Some(mtime) {
            return cached[index].1.clone();
        }
        let Ok(text) = fs::read_to_string(path) else {
            return (String::new(), String::new());
        };
        let mut lines = text.lines();
        let parsed = (
            lines.next().unwrap_or("").trim().to_owned(),
            lines.next().unwrap_or("").trim().to_owned(),
        );
        cached[index] = (Some(mtime), parsed.clone());
        parsed
    }
}

/// How far a marker signed `recorded` can be believed of the process signed `own`: `hook` when the two
/// match, `hook-unverified` when they cannot be compared, `None` when it was written by a previous
/// tenant of the pid — refusing that is the whole point.
fn verdict(recorded: &str, own: &str) -> Option<&'static str> {
    if recorded.is_empty() || own.is_empty() || source_of(recorded) != source_of(own) {
        return Some("hook-unverified");
    }
    (recorded == own).then_some("hook")
}

/// What a signature's source is: `boot` or `wall` — only signatures of one source compare.
fn source_of(signature: &str) -> &str {
    signature.split(':').next().unwrap_or("")
}

/// Where the SessionStart hook leaves the current session id of the client with pid `client`.
pub fn marker_path(env: &Env, client: u32) -> PathBuf {
    places::resolved(env, SESSION_MARKER_DIR).join(client.to_string())
}

/// The identity of the working tree `directory` belongs to, as the hooks name it (`hook_tree_id`),
/// or "" outside one — for the folder the client spawned this process in, and for each root it names.
pub fn tree_id(directory: &Path) -> String {
    reading(directory).1
}

/// The branch git reads in `directory`, or "" when git cannot name one (outside a tree, a detached
/// HEAD, an unborn branch) — the same question the `context` hook asks of a file's folder.
///
/// Asked when a tool call goes up and not once at start-up: a session that switched branches
/// without editing anything would otherwise anchor a write on the branch it left, which nothing
/// ever revisits (ADR-116). The hooks are the finer source and the server prefers them; this fills
/// the window before the session's first file operation (defect 09173aad).
pub fn branch_of(directory: &Path) -> String {
    reading(directory).0
}

/// `(branch, tree identity)` of `directory` from ONE git question — the bridge's old
/// `rev-parse --show-toplevel` now asked as the hooks ask it (`git_facts::of_dir`), so both roads
/// name one tree and the branch arrives with it.
pub fn reading(directory: &Path) -> (String, String) {
    match git_facts::of_dir(directory) {
        Ok(facts) => (facts.branch, facts.tree_id),
        Err(_) => (String::new(), String::new()),
    }
}
