//! The registry read against one machine: which agents are on it, and where each supported level
//! of each agent resolves there. It only reads — PATH, and whether directories exist.
//!
//! What it does not do: tell an agent that is installed from one that has only left a directory
//! behind, or check a version. A directory an agent keeps is evidence enough to say the agent is
//! here; whether it still runs is the live check's question. Where another program writes into the
//! agent's directory too (`~/.copilot/ide/` by Copilot in VS Code), the registry names what only
//! the agent itself keeps there (`detect.dirs[].holding`), and the directory counts only with one
//! of those in it — never by the entries Council itself puts there. For an extension (Copilot in VS Code
//! or in a JetBrains IDE) what is seen is the host application, not the extension: measured on
//! this machine 2026-11-17, `copilot-vscode` is found by `/usr/bin/code` alone.
//!
//! A place is a path with `~` for the home directory and `${NAME:-default}` for a variable the
//! agent itself reads (`${CODEX_HOME:-~/.codex}`; a default may name a variable too), or one such
//! path per system. A variable with no default that is not set leaves the place unresolved, and it
//! is not named.

use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};

use crate::agents::{strings, LEVELS};
use crate::env::Env;
use crate::functions::Gap;

/// `place` on `system`, resolved in `env`; `None` when it does not apply there or cannot resolve.
pub fn resolve(place: &Value, env: &Env, system: &str) -> Option<PathBuf> {
    let template = match place {
        Value::String(path) => path.as_str(),
        Value::Object(by_system) => by_system.get(system)?.as_str()?,
        _ => return None,
    };
    expand(template, env).map(|path| crate::places::native(&path))
}

fn expand(template: &str, env: &Env) -> Option<String> {
    let mut out = String::new();
    let mut rest = template;
    while let Some(start) = rest.find("${") {
        out.push_str(&rest[..start]);
        let end = start + 2 + closing_brace(&rest[start + 2..])?;
        let inner = &rest[start + 2..end];
        let (name, default) = match inner.split_once(":-") {
            Some((name, default)) => (name, Some(default)),
            None => (inner, None),
        };
        match env.get(name) {
            Some(value) => out.push_str(value),
            None => out.push_str(&expand(default?, env)?),
        }
        rest = &rest[end + 1..];
    }
    out.push_str(rest);
    tilde(&out, env)
}

/// Where the `}` that closes a `${` opened just before `text` stands in it: a default may itself
/// name a variable (`${HERMES_HOME:-${LOCALAPPDATA}/hermes}`).
fn closing_brace(text: &str) -> Option<usize> {
    let mut depth = 0usize;
    for (at, byte) in text.bytes().enumerate() {
        match byte {
            b'{' => depth += 1,
            b'}' if depth == 0 => return Some(at),
            b'}' => depth -= 1,
            _ => {}
        }
    }
    None
}

fn tilde(path: &str, env: &Env) -> Option<String> {
    match path.strip_prefix('~') {
        Some(tail) if tail.is_empty() || tail.starts_with('/') => {
            Some(format!("{}{tail}", env.home()?))
        }
        _ => Some(path.to_owned()),
    }
}

/// How the agent was seen on this machine: its binary on PATH, else a directory it keeps.
fn evidence(agent: &Value, env: &Env, system: &str) -> Option<String> {
    for name in strings(&agent["detect"]["binaries"]).unwrap_or_default() {
        if let Some(path) = on_path(name, env, system) {
            return Some(format!("binary {}", path.display()));
        }
    }
    let dirs = agent["detect"]["dirs"].as_array()?;
    dirs.iter()
        .filter_map(|dir| {
            let (place, holding) = match dir.get("holding") {
                Some(holding) => (&dir["place"], strings(holding)),
                None => (dir, None),
            };
            let path = resolve(place, env, system)?;
            let counts = match holding {
                Some(names) => names.iter().any(|name| path.join(name).exists()),
                None => path.is_dir(),
            };
            counts.then_some(path)
        })
        .next()
        .map(|path| format!("directory {}", path.display()))
}

/// `name` as an executable on `env`'s PATH (with `.exe` or `.cmd` on Windows), or None.
pub fn on_path(name: &str, env: &Env, system: &str) -> Option<PathBuf> {
    let suffixes: &[&str] = if system == "windows" {
        &[".exe", ".cmd", ""]
    } else {
        &[""]
    };
    let path = env.get("PATH")?;
    std::env::split_paths(path).find_map(|dir| {
        suffixes
            .iter()
            .map(|suffix| dir.join(format!("{name}{suffix}")))
            .find(|candidate| is_executable(candidate))
    })
}

#[cfg(unix)]
fn is_executable(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    path.metadata()
        .is_ok_and(|meta| meta.is_file() && meta.permissions().mode() & 0o111 != 0)
}

#[cfg(windows)]
fn is_executable(path: &Path) -> bool {
    path.is_file()
}

/// The levels the installer puts into this agent; none while its target is pending.
fn council_levels(agent: &Value) -> Vec<&str> {
    if agent["install"]["target"].is_string() {
        strings(&agent["install"]["levels"]).unwrap_or_default()
    } else {
        Vec::new()
    }
}

fn places(agent: &Value, env: &Env, system: &str) -> Map<String, Value> {
    let mut found = Map::new();
    for level in LEVELS {
        let record = &agent["levels"][level];
        if record["status"] != "supported" {
            continue;
        }
        if let Some(path) = resolve(&record["place"], env, system) {
            found.insert(level.to_owned(), Value::from(path.display().to_string()));
        }
    }
    found
}

/// Every agent of the table on this machine: whether it is here, what Council puts into it, and
/// where each supported level resolves.
pub fn here_json(table: &Value, env: &Env, system: &str) -> Value {
    let agents = table["agents"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let rows: Vec<Value> = agents
        .iter()
        .map(|agent| {
            json!({
                "id": agent["id"],
                "name": agent["name"],
                "found": evidence(agent, env, system),
                "council": council_levels(agent),
                "places": places(agent, env, system),
            })
        })
        .collect();
    Value::Array(rows)
}

/// An agent of the registry seen on this machine, as the installer acts on it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Found {
    pub id: String,
    pub name: String,
    /// What was seen of it: `binary <path>` or `directory <path>`.
    pub seen: String,
    /// The levels Council installs into it; none while its target is pending.
    pub levels: Vec<String>,
    /// Every level Council does not install into it, with why: `withheld` (the target leaves it out
    /// on purpose), `absent` (the agent has none), `unknown` (not established), or `supported` (the
    /// agent has it and Council does not install it yet).
    pub missing: Vec<(String, String)>,
    /// The hooks of the program the agent cannot run, with the kind of gap and why, where Council
    /// installs its hooks: first `hooks` when its adapter is not checked live
    /// (`adapters::unverified`) — said of the level; `hook:part` for a part missing from a hook that
    /// does run there (`adapters::lacks`).
    pub lacks: Vec<(String, Gap, String)>,
}

fn not_installed(agent: &Value, installed: &[&str]) -> Vec<(String, String)> {
    LEVELS
        .iter()
        .filter(|level| !installed.contains(level))
        .map(|level| {
            let why = if agent["install"]["withheld"][*level].is_string() {
                "withheld"
            } else {
                agent["levels"][*level]["status"]
                    .as_str()
                    .unwrap_or("unknown")
            };
            ((*level).to_owned(), why.to_owned())
        })
        .collect()
}

fn lacked_hooks(id: &str, levels: &[&str]) -> Vec<(String, Gap, String)> {
    if !levels.contains(&"hooks") {
        return Vec::new();
    }
    let level = crate::adapters::unverified(id).map(|why| ("hooks", Gap::Council, why));
    level
        .into_iter()
        .chain(crate::adapters::lacks(id).iter().copied())
        .map(|(hook, gap, why)| (hook.to_owned(), gap, why.to_owned()))
        .collect()
}

/// Every agent of the table seen on this machine, in the table's order.
pub fn found(table: &Value, env: &Env, system: &str) -> Vec<Found> {
    let agents = table["agents"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    agents
        .iter()
        .filter_map(|agent| {
            let seen = evidence(agent, env, system)?;
            let levels = council_levels(agent);
            let id = agent["id"].as_str().unwrap_or("");
            Some(Found {
                id: id.to_owned(),
                name: agent["name"].as_str().unwrap_or("").to_owned(),
                seen,
                levels: levels.iter().map(|level| (*level).to_owned()).collect(),
                missing: not_installed(agent, &levels),
                lacks: lacked_hooks(id, &levels),
            })
        })
        .collect()
}

fn joined(pairs: &[(String, String)], between: &str, clean: bool) -> String {
    if pairs.is_empty() {
        return "-".to_owned();
    }
    let said: Vec<String> = pairs
        .iter()
        .map(|(what, why)| {
            let why = if clean {
                why.replace(['|', '\t', '\n'], " ")
            } else {
                why.clone()
            };
            format!("{what}={why}")
        })
        .collect();
    said.join(between)
}

fn without_gaps(lacks: &[(String, Gap, String)]) -> Vec<(String, String)> {
    lacks
        .iter()
        .map(|(hook, _, why)| (hook.clone(), why.clone()))
        .collect()
}

/// One line per agent found here: id, name, what was seen, the levels Council installs into it (`-`
/// for none yet), the levels it does not as `level=why` (`-` for none), and the hooks of the program
/// the agent cannot run as `hook=why|…` (`-` for none) — tab-separated.
pub fn found_lines(table: &Value, env: &Env, system: &str) -> String {
    let mut out = String::new();
    for agent in found(table, env, system) {
        let council = if agent.levels.is_empty() {
            "-".to_owned()
        } else {
            agent.levels.join(",")
        };
        out.push_str(&format!(
            "{}\t{}\t{}\t{council}\t{}\t{}\n",
            agent.id,
            agent.name,
            agent.seen,
            joined(&agent.missing, ",", false),
            joined(&without_gaps(&agent.lacks), "|", true),
        ));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn hermes_places() -> Vec<Value> {
        let table: Value = serde_json::from_str(crate::agents::TABLE).unwrap();
        let hermes = table["agents"]
            .as_array()
            .unwrap()
            .iter()
            .find(|a| a["id"] == "hermes")
            .unwrap()
            .clone();
        let mut places: Vec<Value> = LEVELS
            .iter()
            .map(|level| hermes["levels"][level]["place"].clone())
            .filter(|place| !place.is_null())
            .collect();
        places.extend(hermes["detect"]["dirs"].as_array().unwrap().iter().cloned());
        places
    }

    #[test]
    fn a_default_may_itself_name_a_variable() {
        let place = json!("${HERMES_HOME:-${LOCALAPPDATA}/hermes}/config.yaml");
        let env = Env::from_pairs([("LOCALAPPDATA", "C:/Users/a/AppData/Local")]);
        assert_eq!(
            resolve(&place, &env, "windows"),
            Some(crate::places::native(
                "C:/Users/a/AppData/Local/hermes/config.yaml"
            ))
        );
        let env = env.with("HERMES_HOME", "D:/h");
        assert_eq!(
            resolve(&place, &env, "windows"),
            Some(crate::places::native("D:/h/config.yaml"))
        );
        assert_eq!(resolve(&place, &Env::from_pairs([]), "windows"), None);
    }

    /// Hermes on Windows reads HERMES_HOME first and `%LOCALAPPDATA%\hermes` only without it
    /// (`hermes_constants.get_hermes_home`, 0.23.3): every Windows place of the registry follows.
    #[test]
    fn every_windows_place_of_hermes_follows_hermes_home() {
        let env = Env::from_pairs([
            ("LOCALAPPDATA", "C:/Users/a/AppData/Local"),
            ("HERMES_HOME", "D:/h"),
            ("USERPROFILE", "C:/Users/a"),
        ]);
        for place in hermes_places() {
            let path = resolve(&place, &env, "windows").unwrap();
            assert!(
                path.starts_with(crate::places::native("D:/h")),
                "{place} → {path:?}"
            );
        }
    }
}
