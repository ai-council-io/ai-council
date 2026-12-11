//! `install claude-code uninstall [--link <scripts dir>]`: takes out only what the target put in —
//! the hook registrations whose command runs from Council's tree, the `env` keys it writes (and the
//! block, when that leaves it empty), the `ai-council` server, and the skill and command links that
//! lead into the package. Everything else in those files and directories stays. A file that is not
//! JSON is left as it is, and said.

use std::fs;
use std::path::Path;

use serde_json::{Map, Value};

use super::links::leads_into;
use super::{claude_home, json_file, user_config, Source};
use crate::env::Env;
use crate::install::files::remove_any;
use crate::install::links;
use crate::places::Places;

const WRITTEN_ENV: [&str; 3] = [
    "AI_COUNCIL_URL",
    "AI_COUNCIL_MCP_URL",
    "AI_COUNCIL_API_TOKEN",
];

pub fn run(env: &Env, source: &Source) -> i32 {
    let root = Places::resolve(env).hooks_root;
    let ours = root.join("ai-council-").display().to_string();
    let home = claude_home(env);
    edit(&home.join("settings.json"), |doc| settings(doc, &ours));
    edit(&user_config(env), servers);
    let mut dirs = vec![home.join("skills"), home.join("commands")];
    dirs.extend(
        source
            .project()
            .map(|project| project.join(".claude").join("commands")),
    );
    let commands = source.package(env).join("commands");
    for dir in dirs {
        remove_links(&dir, &commands);
    }
    0
}

/// `change` applied to the file at `path`, written back only when it changed something.
fn edit(path: &Path, change: impl FnOnce(&mut Map<String, Value>) -> bool) {
    let mut doc = match json_file::read_existing(path) {
        Ok(Some(doc)) => doc,
        Ok(None) => return,
        Err(_) => {
            println!(
                "[warn] {} is not JSON, so it was left as it is: take AI Council out of it by hand",
                path.display()
            );
            return;
        }
    };
    if !change(&mut doc) {
        return;
    }
    match json_file::write(path, &doc) {
        Ok(()) => println!(
            "[ok] {}: removed what AI Council had put there; the rest is kept",
            path.display()
        ),
        Err(why) => eprintln!("[warn] {why}"),
    }
}

fn settings(doc: &mut Map<String, Value>, ours: &str) -> bool {
    let mut changed = false;
    if let Some(hooks) = doc.get_mut("hooks").and_then(Value::as_object_mut) {
        for groups in hooks.values_mut() {
            changed |= without_ours(groups, ours);
        }
        hooks.retain(|_, groups| groups.as_array().is_none_or(|groups| !groups.is_empty()));
        if hooks.is_empty() {
            doc.remove("hooks");
        }
    }
    if let Some(block) = doc.get_mut("env").and_then(Value::as_object_mut) {
        let before = block.len();
        for key in WRITTEN_ENV {
            block.remove(key);
        }
        // Emptied by this uninstall, the block is the install's: it creates one to hold its keys.
        // One the person kept empty themselves had nothing taken out and stays.
        if block.len() != before {
            changed = true;
            if block.is_empty() {
                doc.remove("env");
            }
        }
    }
    changed
}

/// The event's groups without the registrations that run from Council's tree; a group left with
/// none goes.
fn without_ours(groups: &mut Value, ours: &str) -> bool {
    let Some(groups) = groups.as_array_mut() else {
        return false;
    };
    let mut changed = false;
    for group in groups.iter_mut() {
        if let Some(entries) = group.get_mut("hooks").and_then(Value::as_array_mut) {
            let before = entries.len();
            entries.retain(|hook| !hook["command"].as_str().unwrap_or("").starts_with(ours));
            changed |= entries.len() != before;
        }
    }
    groups.retain(|group| {
        group["hooks"]
            .as_array()
            .is_some_and(|entries| !entries.is_empty())
    });
    changed
}

fn servers(doc: &mut Map<String, Value>) -> bool {
    doc.get_mut("mcpServers")
        .and_then(Value::as_object_mut)
        .is_some_and(|servers| servers.remove("ai-council").is_some())
}

fn remove_links(dir: &Path, commands: &Path) {
    let Ok(read) = fs::read_dir(dir) else {
        return;
    };
    let mut places: Vec<_> = read.flatten().map(|entry| entry.path()).collect();
    places.sort();
    for place in places {
        let ours = (place.is_symlink() && leads_into(&place, &["skills", "commands"]))
            || hard_linked_command(&place, commands);
        if ours && remove_any(&place).is_ok() {
            println!("[ok] Removed {}", place.display());
        }
    }
}

/// On Windows without Developer Mode a command is a hard link (`install/links.rs`): Council's when
/// its name and bytes are those of a command the package carries.
fn hard_linked_command(place: &Path, commands: &Path) -> bool {
    cfg!(windows)
        && !place.is_symlink()
        && place
            .file_name()
            .is_some_and(|name| links::is_copy_of(place, &commands.join(name)))
}
