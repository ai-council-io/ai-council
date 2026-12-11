//! What the context hook did about one call's place, left for the KB gate running beside it on the
//! same call (CD-4, `knowledge/note/2595e21878294852b6f1874aeefa2995`): `hook_context_outcome_begin`,
//! `hook_context_outcome` and `hook_context_outcome_end` of `common.sh`, in their file format, so a
//! gate still on bash reads what the program leaves.
//!
//! The two hooks run in PARALLEL, so the gate waits: the call is marked `<call>.running` before any
//! work, and its outcome — one line, `kind␟item␟place␟detail` (␟ = U+001F) — is left on EVERY way
//! out, written to a temporary name and renamed so the gate reads the whole line or nothing. One
//! file per call (`tool_use_id`), under the AGENT's directory: parallel calls of one agent, and a
//! subagent sharing its parent's session, must not read each other's answer. Outcomes nobody read
//! are swept after ten minutes.
//!
//! What it does not do: leave anything for a payload without a session or a usable call id — such a
//! call cannot be told apart from another; wait for anything (the gate's side does).

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use crate::window;

const DIR: &str = "context-outcome";
const SEP: char = '\u{1f}';
const SWEEP_AFTER: Duration = Duration::from_secs(600);

/// `hook_context_outcome_dir SESSION AGENT`.
pub fn outcome_dir(root: &Path, session: &str, agent: &str) -> Option<PathBuf> {
    Some(window::agent_dir(root, session, agent)?.join(DIR))
}

/// The outcome of one call, left when this is dropped — the bash hook's EXIT trap.
pub struct Outcome {
    file: Option<PathBuf>,
    kind: String,
    item: String,
    place: String,
    detail: String,
}

impl Outcome {
    /// `hook_context_outcome_begin SESSION AGENT CALL`: the call marked, old outcomes swept.
    pub fn begin(root: &Path, session: &str, agent: &str, call: &str) -> Self {
        Self {
            file: mark(root, session, agent, call),
            kind: "none".to_owned(),
            item: String::new(),
            place: String::new(),
            detail: String::new(),
        }
    }

    /// `hook_context_outcome KIND [ITEM] [DETAIL]`.
    pub fn set(&mut self, kind: &str, item: &str, detail: &str) {
        kind.clone_into(&mut self.kind);
        item.clone_into(&mut self.item);
        detail.clone_into(&mut self.detail);
    }

    /// The place as the person knows it (relative to the checkout), once it is known.
    pub fn place(&mut self, place: &str) {
        place.clone_into(&mut self.place);
    }

    /// Where the outcome goes, if anywhere.
    pub fn file(&self) -> Option<&Path> {
        self.file.as_deref()
    }
}

impl Drop for Outcome {
    /// `hook_context_outcome_end`: one whole line by a rename, and the mark taken away.
    fn drop(&mut self) {
        let Some(file) = &self.file else {
            return;
        };
        let line = format!(
            "{}{SEP}{}{SEP}{}{SEP}{}\n",
            self.kind, self.item, self.place, self.detail
        );
        let partial = suffixed(file, &format!(".tmp.{}", std::process::id()));
        if fs::write(&partial, line).is_ok() && fs::rename(&partial, file).is_err() {
            let _ = fs::remove_file(&partial);
        }
        let _ = fs::remove_file(suffixed(file, ".running"));
    }
}

fn mark(root: &Path, session: &str, agent: &str, call: &str) -> Option<PathBuf> {
    if session.is_empty() || !window::is_plain_name(call) {
        return None;
    }
    let dir = outcome_dir(root, session, agent)?;
    fs::create_dir_all(&dir).ok()?;
    sweep(&dir);
    fs::write(dir.join(format!("{call}.running")), "").ok()?;
    Some(dir.join(call))
}

/// `find DIR -maxdepth 1 -type f -mmin +10 -delete`.
fn sweep(dir: &Path) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let now = SystemTime::now();
    for entry in entries.flatten() {
        let Ok(meta) = entry.metadata() else {
            continue;
        };
        let old = meta
            .modified()
            .ok()
            .and_then(|at| now.duration_since(at).ok())
            .is_some_and(|age| age > SWEEP_AFTER);
        if meta.is_file() && old {
            let _ = fs::remove_file(entry.path());
        }
    }
}

fn suffixed(file: &Path, suffix: &str) -> PathBuf {
    let mut name = file.as_os_str().to_owned();
    name.push(suffix);
    PathBuf::from(name)
}
