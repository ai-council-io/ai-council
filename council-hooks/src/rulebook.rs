//! The project rulebook in a reader's window: `hook_rulebook_marker`, `hook_rulebook_in_window`
//! (with the transcript witness `rulebook_in_window.py`) and `hook_commit_rules_versions` of
//! `common.sh`, and the claim `deliver-to-agent.sh` takes before it fetches — in their files, so the
//! state stays what the bash hooks kept (ADR-123); `completion-check` asks it at the end of a turn.
//!
//! The marker lives in the reader's WINDOW (`crate::window`): a compaction opens a window without
//! it, and a subagent has windows of its own. When the marker is gone — a resumed session, a swept
//! state directory, a failed write — the reader's own transcript may still show the delivery, and
//! then the marker is restored.
//!
//! What it does not do:
//! - read a transcript shape other than the one the bash witness reads: a `tool_result` with
//!   `is_error` whose first line, past the client's prefix and the provenance header, opens with
//!   "<Tool> was not run yet — this session is receiving the project rulebook" and names
//!   "(project <id>)"; a delivery recorded otherwise is not seen, and the rulebook goes out again;
//! - create a versions record by a merge — without the rulebook's own record every rule would read
//!   as new;
//! - leave a stray FILE where a claim directory vanished under it: bash's `touch` would; here a
//!   claim that cannot be read is taken over without being touched.

use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use regex_lite::Regex;
use serde_json::Value;

use crate::{refusal, window};

/// `hook_rulebook_marker SESSION AGENT TRANSCRIPT PROJECT`: where "the rulebook is in this reader's
/// window" is recorded. `transcript` is the reader's own (`window::agent_transcript`).
pub fn marker(
    root: &Path,
    session: &str,
    agent: &str,
    own: window::Transcript,
    project: &str,
) -> Option<PathBuf> {
    let project = if project.is_empty() { "none" } else { project };
    Some(window::window_dir(root, session, agent, own)?.join(format!("rulebook-{project}")))
}

/// `hook_rulebook_in_window`: the marker says so, or the transcript shows the delivery — and then
/// the marker is restored.
pub fn in_window(
    root: &Path,
    session: &str,
    agent: &str,
    own: window::Transcript,
    project: &str,
) -> bool {
    let transcript = own.path;
    let Some(marker) = marker(root, session, agent, own, project) else {
        return false;
    };
    if marker.is_file() {
        return true;
    }
    if transcript.is_empty() || project.is_empty() || !Path::new(transcript).is_file() {
        return false;
    }
    if !transcript_holds(Path::new(transcript), project) {
        return false;
    }
    let _ = File::create(&marker);
    true
}

/// `rulebook_in_window.in_window`: reading back from the end, a delivery of THIS project's rulebook
/// comes before the latest compaction boundary.
pub fn transcript_holds(transcript: &Path, project: &str) -> bool {
    let Some(lines) = lines_of(transcript) else {
        return false;
    };
    let opening = opening();
    for line in lines.iter().rev() {
        let boundary = line.contains("compact_boundary");
        let delivery = line.contains("is receiving the project rulebook");
        if !boundary && !delivery {
            continue;
        }
        let Ok(record) = serde_json::from_str::<Value>(line) else {
            continue;
        };
        if boundary && is_boundary(&record) {
            return false;
        }
        if delivery && is_delivery(&record, project, &opening) {
            return true;
        }
    }
    false
}

fn lines_of(path: &Path) -> Option<Vec<String>> {
    let mut bytes = Vec::new();
    File::open(path).ok()?.read_to_end(&mut bytes).ok()?;
    let text = String::from_utf8_lossy(&bytes);
    Some(
        text.split('\n')
            .filter(|l| !l.is_empty())
            .map(str::to_owned)
            .collect(),
    )
}

/// `_OPENING`: the sentence `deliver-to-agent` opens a rulebook delivery with.
fn opening() -> Regex {
    Regex::new(
        r"^(?:PreToolUse:\S+ hook error: )?(?:This tool|\S+) was not run yet — this session is receiving the project rulebook",
    )
    .expect("the opening is a valid expression")
}

fn is_boundary(record: &Value) -> bool {
    record.get("type").and_then(Value::as_str) == Some("system")
        && record.get("subtype").and_then(Value::as_str) == Some("compact_boundary")
}

/// `_is_delivery`: a refused call's result whose first line is this project's rulebook delivery.
fn is_delivery(record: &Value, project: &str, opening: &Regex) -> bool {
    if record.get("type").and_then(Value::as_str) != Some("user") {
        return false;
    }
    let Some(blocks) = record
        .get("message")
        .and_then(|m| m.get("content"))
        .and_then(Value::as_array)
    else {
        return false;
    };
    let tag = format!("(project {project})");
    blocks.iter().any(|block| {
        block.get("type").and_then(Value::as_str) == Some("tool_result")
            && block.get("is_error") == Some(&Value::Bool(true))
            && head_matches(block, opening, &tag)
    })
}

fn head_matches(block: &Value, opening: &Regex, tag: &str) -> bool {
    let text = refusal::text_of(block);
    let carried = refusal::carrier(&text);
    let head = carried.split('\n').next().unwrap_or("");
    opening.is_match(head) && head.contains(tag)
}

/// How `commit_versions` treats the record it writes into.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    /// The rulebook's delivery: the source becomes the record.
    Replace,
    /// Single rules handed over later: each source row replaces its rule's row; never creates one.
    Merge,
}

/// `hook_commit_rules_versions SOURCE TARGET MODE`: which version of each rule (`fqn<TAB>version`)
/// is now in the reader's window, written beside and renamed in. A failure costs a repeat.
pub fn commit_versions(source: &Path, target: &Path, mode: Mode) {
    let Ok(handed) = fs::read_to_string(source) else {
        return;
    };
    if handed.is_empty() {
        return;
    }
    let text = match mode {
        Mode::Replace => handed,
        Mode::Merge => match fs::read_to_string(target) {
            Ok(held) => merged(&held, &handed),
            Err(_) => return,
        },
    };
    let partial = PathBuf::from(format!("{}.tmp.{}", target.display(), std::process::id()));
    if fs::write(&partial, text).is_err() || fs::rename(&partial, target).is_err() {
        let _ = fs::remove_file(&partial);
    }
}

/// The awk of `hook_commit_rules_versions`: rows of two fields or more, in the order each rule first
/// appears, each the LAST row given for its rule.
fn merged(held: &str, handed: &str) -> String {
    let mut order: Vec<&str> = Vec::new();
    let mut rows: std::collections::HashMap<&str, &str> = std::collections::HashMap::new();
    for line in held.lines().chain(handed.lines()) {
        let mut fields = line.split('\t');
        let (Some(fqn), Some(_)) = (fields.next(), fields.next()) else {
            continue;
        };
        if rows.insert(fqn, line).is_none() {
            order.push(fqn);
        }
    }
    order.iter().map(|fqn| format!("{}\n", rows[fqn])).collect()
}

/// The claim a run takes on fetching the rulebook (`mkdir <marker>.claim`): of everyone who finds the
/// marker missing together, exactly one fetches. Released when dropped, so a run that dies mid-fetch
/// does not lock the rulebook out; one held longer than the grace is taken over rather than believed.
#[derive(Debug)]
pub struct Claim {
    dir: PathBuf,
}

/// How `Claim::take` went.
#[derive(Debug)]
pub enum Taken {
    /// This run holds the claim.
    Fresh(Claim),
    /// Another run's claim, older than the grace, now this run's; its age in seconds.
    TakenOver(Claim, u64),
    /// Another run holds a live claim; its age in seconds.
    Held(u64),
}

impl Claim {
    /// The claim on `marker`'s fetch, as `deliver-to-agent.sh` takes it with `grace`.
    pub fn take(marker: &Path, grace: Duration) -> Taken {
        let dir = PathBuf::from(format!("{}.claim", marker.display()));
        if fs::create_dir(&dir).is_ok() {
            return Taken::Fresh(Self { dir });
        }
        let age = fs::metadata(&dir)
            .and_then(|meta| meta.modified())
            .ok()
            .and_then(|then| SystemTime::now().duration_since(then).ok());
        match age {
            Some(age) if age < grace => Taken::Held(age.as_secs()),
            Some(age) => {
                touch(&dir);
                Taken::TakenOver(Self { dir }, age.as_secs())
            }
            None => Taken::TakenOver(Self { dir }, 0),
        }
    }
}

impl Drop for Claim {
    fn drop(&mut self) {
        let _ = fs::remove_dir(&self.dir);
    }
}

/// `touch` of a directory: its modification time set to now.
fn touch(dir: &Path) {
    if let Ok(file) = File::open(dir) {
        let _ = file.set_modified(SystemTime::now());
    }
}
