//! `install claude-code commands|skill`: the links that put the package's slash commands and its
//! skill into Claude Code.
//!
//! - Commands from a checkout are project-scoped relative links in `<checkout>/.claude/commands`
//!   (`../../scripts/…`, so the checkout can move); from a download they are user-scope absolute
//!   links, since a remote person's working directory is often no project.
//! - A link of OURS — one into the package's `commands/` — that resolves to nothing is taken out
//!   first: the package is replaced whole on every update, the links beside it are not. A link a
//!   person made to anything else stays, dangling or not.
//! - The skill is always at user scope: it teaches the toolset, not a checkout. Whatever is at its
//!   place is replaced — a hand-installed copy is a real directory, and a link made beside it would
//!   land inside it.

use std::fs;
use std::path::Path;

use super::{claude_home, commands_dir, Source, AGENT, PACKAGE};
use crate::env::Env;
use crate::install::files::remove_any;
use crate::install::links;
use crate::install::outcome;

pub fn commands(env: &Env, source: &Source) -> i32 {
    let source_dir = source.package(env).join("commands");
    let destination = commands_dir(env, source);
    prune_retired(&destination);
    if source.project().is_some() {
        // A machine that once installed by download keeps its links at user scope too.
        prune_retired(&claude_home(env).join("commands"));
    }
    for name in entries(&source_dir, |path| path.is_file(), Some("md")) {
        let (target, said) = match source {
            Source::Checkout(_) => (
                Path::new("../../scripts/hooks")
                    .join(PACKAGE)
                    .join("commands")
                    .join(&name),
                "Command",
            ),
            Source::Unpacked => (source_dir.join(&name), "Command (user scope)"),
        };
        if link(&target, &destination.join(&name), false) {
            println!("[ok] {said}: {name}");
        }
    }
    0
}

pub fn skill(env: &Env, source: &Source) -> i32 {
    let source_dir = source.package(env).join("skills");
    let destination = claude_home(env).join("skills");
    for name in entries(&source_dir, |path| path.is_dir(), None) {
        if link(&source_dir.join(&name), &destination.join(&name), true) {
            println!("[ok] Skill (user scope): {name}");
        }
    }
    let ours = destination.join("ai-council");
    if ours.join("SKILL.md").exists() {
        outcome::record(env, AGENT, "skill", true, &ours.display().to_string());
    } else {
        let why = format!(
            "the ai-council skill is not in Council's tree at {}",
            source_dir.display()
        );
        eprintln!("[warn] Claude Code: {why}, so none was linked");
        outcome::record(env, AGENT, "skill", false, &why);
    }
    0
}

/// The names in `dir` that `keep` accepts — with the extension `ext`, when one is given — sorted, as
/// a shell glob lists them.
fn entries(dir: &Path, keep: impl Fn(&Path) -> bool, ext: Option<&str>) -> Vec<String> {
    let Ok(read) = fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut names: Vec<String> = read
        .flatten()
        .map(|entry| entry.path())
        .filter(|path| ext.is_none_or(|ext| path.extension().is_some_and(|e| e == ext)))
        .filter(|path| keep(path))
        .filter_map(|path| {
            path.file_name()
                .map(|name| name.to_string_lossy().into_owned())
        })
        .collect();
    names.sort();
    names
}

/// Whatever is at `place` replaced by a link to `target`; a failure is said and the step goes on.
fn link(target: &Path, place: &Path, directory: bool) -> bool {
    let made = place
        .parent()
        .map_or(Ok(()), |dir| {
            fs::create_dir_all(dir).map_err(|e| e.to_string())
        })
        .and_then(|()| remove_any(place))
        .and_then(|()| {
            let made = if directory {
                links::dir(target, place)
            } else {
                links::file(target, place)
            };
            made.map_err(|e| e.to_string())
        });
    if let Err(why) = &made {
        eprintln!(
            "[warn] could not link {} -> {}: {why}",
            place.display(),
            target.display()
        );
    }
    made.is_ok()
}

/// The dangling links in `dir` that lead into the package's commands, taken out and named.
fn prune_retired(dir: &Path) {
    for name in entries(dir, |path| path.is_symlink() && !path.exists(), Some("md")) {
        let place = dir.join(&name);
        if leads_into(&place, &["commands"]) && links::remove(&place).is_ok() {
            println!("[ok] Removed retired command: {name}");
        }
    }
}

/// Whether the link at `place` points into one of the package's `parts` (`skills`, `commands`).
pub fn leads_into(place: &Path, parts: &[&str]) -> bool {
    let Some(target) = links::target_of(place) else {
        return false;
    };
    let target = target.to_string_lossy().replace('\\', "/");
    parts
        .iter()
        .any(|part| target.contains(&format!("{PACKAGE}/{part}/")))
}
