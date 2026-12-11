//! The reader's base: the commit where the tree a file is read in left Council's default branch —
//! `git merge-base HEAD <default>`, full sha — sent with the context hook's render as `base`, so the
//! server reads the default line as of that commit even for a branch rebased here and not pushed,
//! or one Council has never seen (ADR-233).
//!
//! The default is Council's for the repository whose identity is the tree's `origin`
//! (`placement::project_default_branches`), not what the clone's `origin/HEAD` points at. It is
//! compared against `origin`'s copy of that branch — what Council observes — and against the local
//! branch only when the clone has no such copy.
//!
//! What it does not do: measure a tree whose `origin` is none of the project's repositories (a fork
//! cloned under another address, a tree with no remote) — it sends no base, and the server reads as
//! it does without one; say which of several merge bases git picked after criss-cross merges. A
//! shallow clone needs no check of its own: git answers a base inside the clone or none.

use std::path::Path;

use crate::git::{self, Answer};

/// The longest the question for Council's default branches may hold the call: the base is worth less
/// than what it rides with — a render, a recollection — so it is not given the hook's whole budget.
pub const DEFAULTS_FOR: std::time::Duration = std::time::Duration::from_secs(5);

/// `git merge-base` refused because a revision does not exist (another refusal, 1, is "no base").
const NO_SUCH_REVISION: i32 = 128;

/// The base of the tree at `root`, "" when it cannot be measured. `defaults` — Council's default
/// branch by repository identity — is asked only when the tree has an `origin` to look up.
pub fn measured(root: &str, defaults: impl FnOnce() -> Option<Vec<(String, String)>>) -> String {
    if root.is_empty() {
        return String::new();
    }
    let dir = Path::new(root);
    let address = git::run(dir, &["config", "--get", "remote.origin.url"]).unwrap_or_default();
    let identity = git::identity(address.trim_end_matches('\n'));
    if identity.is_empty() {
        return String::new();
    }
    let default = defaults()
        .unwrap_or_default()
        .into_iter()
        .find(|(known, _)| *known == identity);
    default.map_or_else(String::new, |(_, branch)| against(dir, &branch))
}

/// `merge-base HEAD` with `refs/remotes/origin/<default>`, else — only when that ref does not exist —
/// with `refs/heads/<default>`: a full sha, or "".
pub fn against(dir: &Path, default: &str) -> String {
    for reference in [
        format!("refs/remotes/origin/{default}"),
        format!("refs/heads/{default}"),
    ] {
        match git::ask(dir, &["merge-base", "HEAD", &reference]) {
            Answer::Said(out) => return full_sha(out.trim_end_matches('\n')),
            Answer::Refused(NO_SUCH_REVISION) => {}
            _ => return String::new(),
        }
    }
    String::new()
}

/// `text` when it is a whole object name (SHA-1 or SHA-256, lowercase hex), else "".
fn full_sha(text: &str) -> String {
    let hex = text
        .bytes()
        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
    if hex && matches!(text.len(), 40 | 64) {
        text.to_owned()
    } else {
        String::new()
    }
}
