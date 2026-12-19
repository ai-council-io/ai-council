//! Council's skill in an agent's skills directory: a link to the skill in Council's tree, or — for an
//! agent the registry names as not following a link there (`install.skill.windows = "copy"`) — a
//! copy marked as Council's (`COPY_MARK`). Several agents read one directory (`~/.agents/skills`: Zed
//! and Goose), so a link already there to Council's skill is left, and the uninstall takes out only
//! a link into Council's tree or a marked copy. A real directory of the same name without the mark
//! is a person's skill, and is never replaced.
//!
//! What it does not do: keep a copy current between installs. A copy is as new as the last install
//! or self-update, which writes it again whenever the skill changed.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use serde_json::Value;

use crate::env::Env;
use crate::install::files::link_dir;
use crate::install::links;
use crate::places::Places;

/// Marks a directory as Council's copy of its skill: such a directory is replaced and taken out
/// like a link; one without it is a person's.
pub const COPY_MARK: &str = ".ai-council-copy";

/// Where Council's skills live in the hooks root — in a checkout's install, a link into it.
pub fn source(env: &Env) -> PathBuf {
    Places::resolve(env)
        .hooks_root
        .join("ai-council-conventions")
        .join("skills")
}

/// The skill directories Council's tree holds, by name in sorted order.
fn names(root: &Path) -> Vec<String> {
    let Ok(read) = fs::read_dir(root) else {
        return Vec::new();
    };
    let mut names: Vec<String> = read
        .flatten()
        .filter(|entry| entry.path().is_dir())
        .filter_map(|entry| entry.file_name().into_string().ok())
        .filter(|name| !name.starts_with('.'))
        .collect();
    names.sort();
    names
}

/// Each destination link for the skills in Council's tree, under the agent's skills place.
pub fn destinations(place: Option<&PathBuf>, env: &Env) -> Vec<PathBuf> {
    let Some(place) = place else {
        return Vec::new();
    };
    names(&source(env))
        .into_iter()
        .map(|name| place.join(name))
        .collect()
}

/// Every skill in Council's tree into the agent's skills directory, linked or copied.
pub fn put_all(place: &Path, env: &Env, copy: bool) -> Result<String, String> {
    let root = source(env);
    let names = names(&root);
    if names.is_empty() {
        return Err(format!(
            "Council's tree holds no skills at {}",
            root.display()
        ));
    }
    let (mut said, mut errors) = (Vec::new(), Vec::new());
    for name in names {
        let (link, skill) = (place.join(&name), root.join(&name));
        match if copy {
            put_copy(&link, &skill)
        } else {
            put(&link, &skill)
        } {
            Ok(line) => said.push(line),
            Err(why) => errors.push(why),
        }
    }
    if errors.is_empty() {
        Ok(said.join("; "))
    } else {
        Err(errors.join("; "))
    }
}

/// Whether the registry gives this agent a copy of the skill on Windows, where Council's links are
/// junctions: an agent measured not to list a junction in its skills directory.
pub fn copies_on_windows(record: &Value) -> bool {
    record["install"]["skill"]["windows"] == "copy"
}

pub fn put(link: &Path, skill: &Path) -> Result<String, String> {
    if links::is_link(link) {
        if links::target_of(link).is_some_and(|target| target == skill) {
            return Ok(format!("{}: the skill already in place", link.display()));
        }
        links::remove(link)
            .map_err(|error| format!("could not replace {}: {error}", link.display()))?;
    } else if link.exists() {
        take_out_own_copy(link)?;
    }
    if let Some(dir) = link.parent() {
        fs::create_dir_all(dir)
            .map_err(|error| format!("could not create {}: {error}", dir.display()))?;
    }
    link_dir(skill, link)?;
    Ok(format!("{}: the skill linked", link.display()))
}

/// Council's skill copied to `dir` with its mark; nothing changes when the copy already holds the
/// skill as it is.
pub fn put_copy(dir: &Path, skill: &Path) -> Result<String, String> {
    if links::is_link(dir) {
        links::remove(dir)
            .map_err(|error| format!("could not replace {}: {error}", dir.display()))?;
    } else if dir.exists() {
        if dir.join(COPY_MARK).is_file() && same_tree(skill, dir) {
            return Ok(format!("{}: the skill already in place", dir.display()));
        }
        take_out_own_copy(dir)?;
    }
    copy_tree(skill, dir)
        .and_then(|()| {
            let mark = format!(
                "Council's copy of {}; written again by every install\n",
                skill.display()
            );
            fs::write(dir.join(COPY_MARK), mark)
        })
        .map_err(|error| format!("could not copy the skill to {}: {error}", dir.display()))?;
    Ok(format!("{}: the skill copied", dir.display()))
}

/// Every skill of Council's under `place` taken out; a person's skill there stays.
pub fn drop_all(place: &Path, hooks_root: &Path) -> Result<String, String> {
    let Ok(read) = fs::read_dir(place) else {
        return Ok(format!("{}: no Council skill", place.display()));
    };
    let mut paths: Vec<PathBuf> = read.flatten().map(|entry| entry.path()).collect();
    paths.sort();
    let mut said = Vec::new();
    for path in paths {
        let line = drop(&path, hooks_root)?;
        if !line.ends_with(": no Council skill") {
            said.push(line);
        }
    }
    if said.is_empty() {
        Ok(format!("{}: no Council skill", place.display()))
    } else {
        Ok(said.join("; "))
    }
}

pub fn drop(link: &Path, hooks_root: &Path) -> Result<String, String> {
    if !links::is_link(link) && link.join(COPY_MARK).is_file() {
        fs::remove_dir_all(link)
            .map_err(|error| format!("could not remove {}: {error}", link.display()))?;
        return Ok(format!("{}: the skill copy taken out", link.display()));
    }
    let ours = links::is_link(link)
        && links::target_of(link).is_some_and(|target| target.starts_with(hooks_root));
    if !ours {
        return Ok(format!("{}: no Council skill", link.display()));
    }
    links::remove(link).map_err(|error| format!("could not remove {}: {error}", link.display()))?;
    Ok(format!("{}: the skill link taken out", link.display()))
}

/// A directory in the way: Council's own copy goes, anything else is a person's and refuses.
fn take_out_own_copy(dir: &Path) -> Result<(), String> {
    if !dir.join(COPY_MARK).is_file() {
        return Err(format!(
            "{} is a skill of the same name that is not Council's; it was left as it is",
            dir.display()
        ));
    }
    fs::remove_dir_all(dir).map_err(|error| format!("could not replace {}: {error}", dir.display()))
}

fn copy_tree(from: &Path, to: &Path) -> io::Result<()> {
    fs::create_dir_all(to)?;
    for entry in fs::read_dir(from)? {
        let entry = entry?;
        let target = to.join(entry.file_name());
        if fs::metadata(entry.path())?.is_dir() {
            copy_tree(&entry.path(), &target)?;
        } else {
            fs::copy(entry.path(), &target)?;
        }
    }
    Ok(())
}

/// Whether `copy` holds exactly the files of `skill`, besides the mark.
fn same_tree(skill: &Path, copy: &Path) -> bool {
    let names = |dir: &Path| -> Option<Vec<String>> {
        let mut names: Vec<String> = fs::read_dir(dir)
            .ok()?
            .filter_map(|entry| entry.ok()?.file_name().into_string().ok())
            .filter(|name| name != COPY_MARK)
            .collect();
        names.sort();
        Some(names)
    };
    let (Some(wanted), Some(held)) = (names(skill), names(copy)) else {
        return false;
    };
    wanted == held
        && wanted.iter().all(|name| {
            let (a, b) = (skill.join(name), copy.join(name));
            if a.is_dir() {
                same_tree(&a, &b)
            } else {
                fs::read(&a)
                    .ok()
                    .is_some_and(|bytes| fs::read(&b).ok() == Some(bytes))
            }
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn source(root: &Path, text: &str) -> std::path::PathBuf {
        let skill = root.join("tree").join("skills").join("ai-council");
        fs::create_dir_all(skill.join("references")).unwrap();
        fs::write(skill.join("SKILL.md"), text).unwrap();
        fs::write(skill.join("references").join("tools.md"), "tools").unwrap();
        skill
    }

    #[test]
    fn a_copy_is_made_marked_and_kept_while_it_is_the_same() {
        let root = tempfile::tempdir().unwrap();
        let skill = source(root.path(), "v1");
        let dir = root.path().join("agent").join("skills").join("ai-council");
        assert!(put_copy(&dir, &skill)
            .unwrap()
            .ends_with("the skill copied"));
        assert!(!links::is_link(&dir));
        assert_eq!(fs::read_to_string(dir.join("SKILL.md")).unwrap(), "v1");
        assert!(dir.join("references").join("tools.md").is_file());
        assert!(dir.join(COPY_MARK).is_file());
        assert!(put_copy(&dir, &skill)
            .unwrap()
            .ends_with("already in place"));
        fs::write(skill.join("SKILL.md"), "v2").unwrap();
        assert!(put_copy(&dir, &skill)
            .unwrap()
            .ends_with("the skill copied"));
        assert_eq!(fs::read_to_string(dir.join("SKILL.md")).unwrap(), "v2");
    }

    #[test]
    fn a_person_s_skill_of_the_same_name_is_never_replaced() {
        let root = tempfile::tempdir().unwrap();
        let skill = source(root.path(), "council");
        let dir = root.path().join("skills").join("ai-council");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("SKILL.md"), "mine").unwrap();
        assert!(put_copy(&dir, &skill).is_err());
        assert!(put(&dir, &skill).is_err());
        assert!(drop(&dir, &root.path().join("tree"))
            .unwrap()
            .ends_with("no Council skill"));
        assert_eq!(fs::read_to_string(dir.join("SKILL.md")).unwrap(), "mine");
    }

    #[test]
    fn a_link_and_a_copy_replace_each_other_and_both_are_taken_out() {
        let root = tempfile::tempdir().unwrap();
        let tree = root.path().join("tree");
        let skill = source(root.path(), "council");
        let dir = root.path().join("skills").join("ai-council");
        put(&dir, &skill).unwrap();
        assert!(links::is_link(&dir));
        put_copy(&dir, &skill).unwrap();
        assert!(!links::is_link(&dir) && dir.join(COPY_MARK).is_file());
        assert!(drop(&dir, &tree)
            .unwrap()
            .ends_with("the skill copy taken out"));
        assert!(!dir.exists());
        put_copy(&dir, &skill).unwrap();
        put(&dir, &skill).unwrap();
        assert!(links::is_link(&dir));
        assert!(
            skill.join("SKILL.md").is_file(),
            "taking a link out never touches its target"
        );
    }

    /// Antigravity CLI 1.5.20 on Windows lists a plain directory and a directory symlink of
    /// `~/.gemini/config/skills` and never a junction (HK-7.15); Crush 0.104.0 lists only a plain
    /// directory of `~/.config/crush/skills` (HK-7.16): both get a copy there. An agent measured
    /// to follow a junction keeps the link.
    #[test]
    fn the_registry_names_who_gets_a_copy_on_windows() {
        let table: Value = serde_json::from_str(crate::agents::TABLE).unwrap();
        let record = |id: &str| {
            table["agents"]
                .as_array()
                .unwrap()
                .iter()
                .find(|a| a["id"] == id)
                .unwrap()
                .clone()
        };
        for id in ["antigravity", "crush"] {
            assert!(copies_on_windows(&record(id)), "{id}");
        }
        for id in [
            "gemini-cli",
            "grok-build",
            "qwen-code",
            "codex",
            "hermes",
            "pi",
            "oh-my-pi",
            "opencode",
        ] {
            assert!(!copies_on_windows(&record(id)), "{id}");
        }
    }
}
