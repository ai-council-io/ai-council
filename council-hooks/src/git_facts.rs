//! What the context hook tells the server about where a file is read, as `context.sh` measures it:
//! the branch and the tree of the FILE from one `git rev-parse --abbrev-ref HEAD --show-toplevel`
//! (a second git process costs about 1.5 ms on a hook the agent waits for), the tree hashed by
//! `hook_tree_id` (a checkout path carries user and customer names and is only ever compared), and
//! the tree the SESSION works in, which is not always the file's — asked of git once per directory
//! per session and cached under `<session>/tree-of-cwd/` (`knowledge/decision/22d5c4d67d6c48f4a04aa1df81298dfe`
//! and ADR-061 §13 for why the server is told both).
//!
//! On an unborn branch (a repository with no commit yet) the first question is refused, and the one
//! asked after the refusal — `rev-parse --show-toplevel`, the MCP bridge's own question — names the
//! tree, so both roads name one tree (`knowledge/note/6f3c0bd4cc85472d99999f6c908ee0d3`).
//!
//! What it does not do: name a branch for a detached HEAD or for an unborn one (the gateway does not
//! remember a reading without a branch); say why git refused beyond its first line.

use std::fs;
use std::path::Path;

use crate::child;
use crate::git::{self, Answer};
use crate::reanalysis::digest_of;

/// The file's reading: its branch ("" for none) and the hashed tree ("" when git cannot answer).
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Facts {
    pub branch: String,
    pub root: String,
    pub tree_id: String,
}

/// `hook_tree_id TOPLEVEL`: the first 16 hex digits of the toplevel's SHA-256, "" for none.
pub fn tree_id(toplevel: &str) -> String {
    if toplevel.is_empty() {
        String::new()
    } else {
        digest_of(toplevel, 16)
    }
}

/// The branch and tree of the file at `file_path`; `Err` carries git's first line of refusal for the
/// log — the facts are then empty, and the read goes on without them.
pub fn of_file(file_path: &str) -> Result<Facts, String> {
    let dir = match Path::new(file_path).parent() {
        Some(parent) if !parent.as_os_str().is_empty() => parent,
        _ if file_path.starts_with('/') => Path::new("/"),
        _ => Path::new("."),
    };
    of_dir(dir)
}

/// The branch and tree of the directory `dir`, as [`of_file`] reads a file's.
pub fn of_dir(dir: &Path) -> Result<Facts, String> {
    let out = match git::ask(
        dir,
        &["rev-parse", "--abbrev-ref", "HEAD", "--show-toplevel"],
    ) {
        Answer::Said(out) => out,
        Answer::Refused(_) => return toplevel_after_refusal(dir).map(|root| of_root(root, "")),
        unasked => return Err(unasked.unasked().unwrap_or_default().to_owned()),
    };
    // `read -r` drops leading and trailing blanks of each line; a path that ends in one is read so.
    let mut lines = out.lines().map(|line| line.trim_matches([' ', '\t']));
    let branch = lines.next().unwrap_or("");
    let root = lines.next().unwrap_or("").to_owned();
    Ok(of_root(root, if branch == "HEAD" { "" } else { branch }))
}

fn of_root(root: String, branch: &str) -> Facts {
    Facts {
        branch: branch.to_owned(),
        tree_id: tree_id(&root),
        root,
    }
}

/// After the first question was refused: the toplevel, when `dir` is in a tree whose branch is
/// unborn; else git's first line of refusal. Asked within the same time limit as the question.
fn toplevel_after_refusal(dir: &Path) -> Result<String, String> {
    let mut command = std::process::Command::new("git");
    command
        .args(["-c", "safe.directory=*", "-C"])
        .arg(dir)
        .args(["rev-parse", "--show-toplevel"])
        .stdin(std::process::Stdio::null());
    let Some(out) = child::capture_within(&mut command, git::TIMEOUT) else {
        return Err(git::UNFINISHED.to_owned());
    };
    let text = String::from_utf8_lossy(&[out.stdout, out.stderr].concat()).into_owned();
    let first = text.lines().next().unwrap_or("").trim_matches([' ', '\t']);
    if out.code == 0 && !first.is_empty() {
        Ok(first.to_owned())
    } else {
        Err(first.to_owned())
    }
}

/// `SESSION_TREE_ID`: the tree of the session's working directory `cwd`. The file's own when `cwd`
/// IS its tree; else cached per directory in the session's directory — session-level on purpose,
/// a fact about the filesystem every agent of the conversation would compute alike.
pub fn session_tree_id(session_dir: &Path, cwd: &str, file: &Facts) -> String {
    if cwd.is_empty() {
        return String::new();
    }
    if cwd == file.root {
        return file.tree_id.clone();
    }
    let cache = session_dir.join("tree-of-cwd").join(digest_of(cwd, 32));
    let id = if cache.is_file() {
        let held = fs::read_to_string(&cache).unwrap_or_default();
        held.trim_end_matches('\n').to_owned()
    } else {
        let root = git::run(Path::new(cwd), &["rev-parse", "--show-toplevel"]).unwrap_or_default();
        let id = tree_id(root.trim_end_matches('\n'));
        let _ = fs::create_dir_all(cache.parent().unwrap_or(session_dir));
        let _ = fs::write(&cache, &id);
        id
    };
    // A cache file is data read back from disk, not an answer: anything but a digest is none.
    if id
        .bytes()
        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        id
    } else {
        String::new()
    }
}
