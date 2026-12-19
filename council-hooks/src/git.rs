//! What a hook asks git, the way the bash hooks ask it: `git -c safe.directory=* -C <dir> …`, no
//! stdin, a short time limit, an answer only on exit 0 — so a checkout owned by another user is not
//! refused, and a hung git does not hold the agent's call. Also the identity of a remote address, by
//! the rule of `scripts/hooks/ai-council-conventions/repo_identity.py` (`identity`, `identity_digest`),
//! which `tests/git.rs` holds this to.
//!
//! Every question has one answer (`Answer`): what git said, that it refused (a non-zero exit — not a
//! repository, no such ref), that it could not be run at all, or that it did not finish in time. A
//! caller that turns "no answer" into a claim about a file (`placement::file_facts`) tells the last
//! two from a refusal; `run` and `exit_code` keep only what git said, for callers to whom any
//! missing answer means the same "nothing here".
//!
//! What it does not do: keep a path git names in bytes that are not UTF-8 — they reach the caller
//! as lossy text (U+FFFD), where Python kept them as surrogate escapes.

use std::fs;
use std::io::Read;
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::Duration;

use ring::digest;

use crate::child::{self, NoAnswer};

/// How long one git question may take before it counts as unanswered.
pub const TIMEOUT: Duration = Duration::from_secs(5);

/// What a fact says when git could not be asked because it could not be started.
pub const NOT_RUN: &str = "git could not be run here";
/// What a fact says when git started and did not answer within `TIMEOUT`, or was ended by a signal.
pub const UNFINISHED: &str = "git did not finish its answer here";

/// What git answered one question.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Answer {
    /// Exit 0, and its stdout.
    Said(String),
    /// It ran and refused, with this exit code.
    Refused(i32),
    /// It could not be started: not on the PATH, or not runnable.
    NotRun,
    /// It started and did not finish within `TIMEOUT`, or a signal ended it.
    Unfinished,
}

impl Answer {
    /// The words for a question nobody could put to git, or `None` when git answered (said or refused).
    pub fn unasked(&self) -> Option<&'static str> {
        match self {
            Self::NotRun => Some(NOT_RUN),
            Self::Unfinished => Some(UNFINISHED),
            Self::Said(_) | Self::Refused(_) => None,
        }
    }
}

/// What git answered to `args` in `dir`.
pub fn ask(dir: &Path, args: &[&str]) -> Answer {
    let mut command = Command::new("git");
    command
        .args(["-c", "safe.directory=*", "-C"])
        .arg(dir)
        .args(args)
        .stdin(Stdio::null())
        .stderr(Stdio::null());
    match child::answer_within(&mut command, TIMEOUT) {
        Ok((0, out)) => Answer::Said(out),
        Ok((code, _)) => Answer::Refused(code),
        Err(NoAnswer::NotStarted(_)) => Answer::NotRun,
        Err(NoAnswer::Unfinished) => Answer::Unfinished,
    }
}

/// git's stdout for `args` in `dir`, or `None` when it refused, failed to start or ran out of time.
pub fn run(dir: &Path, args: &[&str]) -> Option<String> {
    match ask(dir, args) {
        Answer::Said(out) => Some(out),
        _ => None,
    }
}

/// git's exit code for `args` in `dir`, or `None` when it failed to start, ran out of time or was
/// ended by a signal — for a question git answers with its code (`merge-base --is-ancestor`).
pub fn exit_code(dir: &Path, args: &[&str]) -> Option<i32> {
    match ask(dir, args) {
        Answer::Said(_) => Some(0),
        Answer::Refused(code) => Some(code),
        Answer::NotRun | Answer::Unfinished => None,
    }
}

/// The paths of `git status --porcelain=v1 -z`: an `XY path` record each; a rename or a copy carries
/// its source as the next record, and both names are dirty.
pub fn status_paths(raw: &str) -> Vec<String> {
    let mut paths = Vec::new();
    let mut records = raw.split('\0');
    while let Some(record) = records.next() {
        if record.len() < 4 || !record.is_char_boundary(3) {
            continue;
        }
        paths.push(record[3..].to_owned());
        if matches!(record.as_bytes()[0], b'R' | b'C') {
            if let Some(source) = records.next() {
                paths.push(source.to_owned());
            }
        }
    }
    paths
}

/// The most untracked paths whose content is read to tell a file from a screenshot. Past it the tree
/// is a dump rather than a change, and every path counts: a bound on what the hook may spend, never
/// a silent omission (`knowledge/decision/ed41cb048fae4c3194d96af3fbadd009`).
const CHECKED_UNTRACKED: usize = 500;

/// How much of a file is read to tell text from binary — git's own rule and git's own number.
const BINARY_LOOK: usize = 8_000;

/// The changes that count as work: what `git diff --name-only -z HEAD` names in `dir`, and the files
/// the session created — untracked, unnamed by any diff — that `exclude` does not cover. The one
/// definition of a change, so `completion-check`, `doc-reminder` and `finish_analysis` agree. Empty
/// outside a repository and when git gives no answer.
pub fn changed_files(dir: &Path, exclude: &str) -> Vec<String> {
    let diff = run(dir, &["diff", "--name-only", "-z", "HEAD"]).unwrap_or_default();
    let mut paths: Vec<String> = diff
        .split('\0')
        .filter(|path| !path.is_empty() && !crate::exclude::is_excluded(path, exclude))
        .map(str::to_owned)
        .collect();
    paths.extend(untracked_work(dir, exclude));
    paths
}

/// The untracked paths that count as work: files git does not ignore (`--exclude-standard`, so
/// `.gitignore`, `.git/info/exclude` and `core.excludesFile` all apply), that `exclude` does not
/// cover, and that are not binary. A checklist asks about tests, linting and types; a screenshot
/// can be checked for none of them, and holding every turn on one is the defect's other side.
fn untracked_work(dir: &Path, exclude: &str) -> Vec<String> {
    let listed =
        run(dir, &["ls-files", "--others", "--exclude-standard", "-z"]).unwrap_or_default();
    listed
        .split('\0')
        .filter(|path| !path.is_empty() && !crate::exclude::is_excluded(path, exclude))
        .enumerate()
        .filter(|(read, path)| *read >= CHECKED_UNTRACKED || !is_binary(&dir.join(path)))
        .map(|(_, path)| path.to_owned())
        .collect()
}

/// Whether git would call this file binary: a NUL byte in its first bytes. A file that cannot be
/// read counts as work — a path that vanished between the listing and the question proves nothing.
fn is_binary(path: &Path) -> bool {
    let mut look = [0u8; BINARY_LOOK];
    let Ok(mut file) = fs::File::open(path) else {
        return false;
    };
    let read = file.read(&mut look).unwrap_or(0);
    look[..read].contains(&0)
}

/// The identity of one address — `host/path` lowercased, or `path:<path>` on disk — or "" when it
/// names no repository.
pub fn identity(address: &str) -> String {
    let address = address.trim();
    if let Some((scheme, rest)) = address.split_once("://") {
        let (netloc, path) = split_netloc(rest);
        return if scheme == "file" {
            on_a_path(path)
        } else {
            on_a_host(&hostname(netloc), path)
        };
    }
    if address.starts_with('/') {
        return on_a_path(address);
    }
    match address.split_once(':') {
        Some((before, path)) if !before.contains('/') => {
            on_a_host(before.rsplit('@').next().unwrap_or(""), path)
        }
        _ => String::new(),
    }
}

/// The digest of `dir`'s `origin` the project lookup sends: 16 hex digits of its identity, "" with none.
pub fn remote_digest(dir: &Path) -> String {
    let address = run(dir, &["config", "--get", "remote.origin.url"]).unwrap_or_default();
    let known = identity(address.trim_end_matches('\n'));
    if known.is_empty() {
        return known;
    }
    let hash = digest::digest(&digest::SHA256, known.as_bytes());
    hash.as_ref()
        .iter()
        .take(8)
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

/// `urlsplit`'s netloc and path of what follows `scheme://`: the path starts at the first `/` and
/// ends at a query or a fragment.
fn split_netloc(rest: &str) -> (&str, &str) {
    let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
    let (netloc, tail) = rest.split_at(end);
    let path_end = tail.find(['?', '#']).unwrap_or(tail.len());
    (netloc, &tail[..path_end])
}

/// `urlsplit(...).hostname`: what follows the last `@`, without a port, brackets off, lowercased.
fn hostname(netloc: &str) -> String {
    let host = netloc.rsplit('@').next().unwrap_or("");
    let bare = match host.strip_prefix('[') {
        Some(inner) => inner.split(']').next().unwrap_or(""),
        None => host.split(':').next().unwrap_or(""),
    };
    bare.to_lowercase()
}

fn on_a_host(host: &str, path: &str) -> String {
    let path = path.trim_matches('/');
    let path = path
        .strip_suffix(".git")
        .unwrap_or(path)
        .trim_end_matches('/');
    if host.is_empty() || path.is_empty() {
        return String::new();
    }
    format!("{host}/{path}").to_lowercase()
}

fn on_a_path(path: &str) -> String {
    let path = path.trim_end_matches('/');
    let path = path
        .strip_suffix(".git")
        .unwrap_or(path)
        .trim_end_matches('/');
    if path.is_empty() {
        String::new()
    } else {
        format!("path:{path}")
    }
}
