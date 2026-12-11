//! What the writer's working tree held when knowledge was written — the reading `knowledge-tree`
//! sends (R-KR-55, ADR-195 amendment 2026-10-08), read as `knowledge_tree.py reading` read it: the
//! commit the tree stands on, every path git calls dirty with the line's fingerprint of its working
//! copy, and whether HEAD was ahead of Council's default branch.
//!
//! What it does not do: decide what a dirty file means for an entry (graph-service intersects them
//! with the files the entry is about); read a tree git cannot read — the reading is `unknown`, never
//! an empty "read" that would claim the work was committed; fingerprint a file over
//! `MAX_FILE_BYTES` or past `MAX_READ_BYTES` in one reading (such a file goes without one); decide
//! whether a branch was merged — only whether HEAD was ahead of the default when the entry was written.

use std::fs;
use std::path::Path;

use serde_json::{json, Map, Value};

use crate::fingerprint;
use crate::git;

/// The ceiling on dirty paths in one reading — `graph_service.domain.uncommitted.MAX_DIRTY_PATHS`.
pub const MAX_DIRTY_PATHS: usize = 2_000;
/// The ceiling on the body, well under nginx's default `client_max_body_size` of 1 MB on `/api/`.
pub const MAX_BODY_BYTES: usize = 256 * 1024;
/// The largest working copy fingerprinted, and the most bytes one reading reads to fingerprint.
pub const MAX_FILE_BYTES: u64 = 2 * 1024 * 1024;
pub const MAX_READ_BYTES: u64 = 64 * 1024 * 1024;

/// The tree at `cwd`: `{"state": "read", "head", "root", "dirty", "fingerprints", "truncated"}`,
/// or `{"state": "unknown"}`.
pub fn read(cwd: &Path) -> Value {
    let top = git::run(cwd, &["rev-parse", "--show-toplevel"]);
    let status = top.as_ref().and_then(|_| {
        git::run(
            cwd,
            &["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        )
    });
    let (Some(top), Some(status)) = (top, status) else {
        return json!({"state": "unknown"});
    };
    let head = git::run(cwd, &["rev-parse", "--verify", "-q", "HEAD"]).unwrap_or_default();
    let root = top.trim().to_owned();
    let (dirty, prints, truncated) =
        dirty_and_prints(Path::new(&root), &git::status_paths(&status));
    json!({
        "state": "read", "head": head.trim(), "root": root, "dirty": dirty,
        "fingerprints": prints, "truncated": truncated,
    })
}

fn dirty_and_prints(root: &Path, paths: &[String]) -> (Vec<String>, Map<String, Value>, bool) {
    let mut dirty: Vec<String> = Vec::new();
    let mut prints = Map::new();
    let (mut size, mut read) = (0_usize, 0_u64);
    for path in paths {
        if dirty.contains(path) {
            continue;
        }
        size += path.len() + 48;
        if dirty.len() >= MAX_DIRTY_PATHS || size > MAX_BODY_BYTES {
            return (dirty, prints, true);
        }
        dirty.push(path.clone());
        if let Some(print) = print_of(&root.join(path), &mut read) {
            prints.insert(path.clone(), Value::String(print));
        }
    }
    (dirty, prints, false)
}

/// "" for a dirty path with no file (deleted); the fingerprint of a file small enough to read;
/// `None` when it is not a file, too large, past the reading's budget or unreadable.
fn print_of(copy: &Path, read: &mut u64) -> Option<String> {
    if !copy.exists() {
        return Some(String::new());
    }
    let meta = fs::metadata(copy).ok()?;
    let length = meta.len();
    if !meta.is_file() || length > MAX_FILE_BYTES || *read + length > MAX_READ_BYTES {
        return None;
    }
    *read += length;
    fingerprint::of_file(&fs::read(copy).ok()?)
}

/// Council's default branch for the repository the tree at `root` is: the project's only
/// repository, or the one named like the tree's directory (`-` and `_` alike). "" when it cannot tell.
pub fn default_branch_of(root: &str, repositories: &[Value]) -> String {
    let branch = |repository: &Value| text(&repository["default_branch"]);
    if repositories.len() == 1 {
        return branch(&repositories[0]);
    }
    let fold = |name: &str| name.to_lowercase().replace('_', "-");
    let folded = fold(&base_name(root));
    let named: Vec<&Value> = repositories
        .iter()
        .filter(|r| {
            folded == fold(&text(&r["name"])) || folded == fold(&base_name(&text(&r["local_path"])))
        })
        .collect();
    if named.len() == 1 {
        branch(named[0])
    } else {
        String::new()
    }
}

/// Was HEAD ahead of `default` — a commit the default does not hold? `yes` only when the tree has the
/// default under `refs/heads` or `refs/remotes/origin`, is not shallow, and no such ref holds HEAD;
/// `no` when one holds it; `unknown` otherwise.
pub fn head_ahead(cwd: &Path, head: &str, default: &str) -> Value {
    let answer = |ahead: &str| json!({"default": default, "ahead": ahead});
    let shallow = git::run(cwd, &["rev-parse", "--is-shallow-repository"]).unwrap_or_default();
    if head.is_empty() || default.is_empty() || shallow.trim() != "false" {
        return answer("unknown");
    }
    let refs: Vec<String> = [
        format!("refs/heads/{default}"),
        format!("refs/remotes/origin/{default}"),
    ]
    .into_iter()
    .filter(|r| {
        git::run(cwd, &["rev-parse", "--verify", "-q", r]).is_some_and(|out| !out.is_empty())
    })
    .collect();
    let held: Vec<Option<bool>> = refs.iter().map(|r| ancestry(cwd, head, r)).collect();
    if refs.is_empty() || held.contains(&None) {
        return answer("unknown");
    }
    answer(if held.contains(&Some(true)) {
        "no"
    } else {
        "yes"
    })
}

fn ancestry(cwd: &Path, commit: &str, reference: &str) -> Option<bool> {
    match git::exit_code(cwd, &["merge-base", "--is-ancestor", commit, reference])? {
        0 => Some(true),
        1 => Some(false),
        _ => None,
    }
}

/// `str(value or "")`: a string as it is, a number or a boolean as its text, anything empty as "".
fn text(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        Value::Null | Value::Bool(false) => String::new(),
        other => other.to_string(),
    }
}

fn base_name(path: &str) -> String {
    Path::new(path)
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_default()
}
