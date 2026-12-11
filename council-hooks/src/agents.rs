//! The registry of agents for code (`agents.json`, HK-7.1): for each agent, how it is found on a
//! machine, where each level of Council would live in it — hooks, MCP, skill, rules file — and
//! what the installer puts there. The program carries the one table, read at build time; the
//! installer and the gates read the same file.
//!
//! What it does not do: prove a record true. A record says where an agent keeps something, with
//! its sources; only a live run of that agent proves it, and the date of that proof belongs to
//! the program's agent × level table in the knowledge base, not here. `problems` judges that a
//! record is complete, never that it is right.

use std::collections::BTreeSet;

use serde_json::Value;

use crate::env::Env;

pub const TABLE: &str = include_str!("../agents.json");

/// One agent's hooks level, as `build.rs` writes it from `TABLE` for the hook path; "" for a field
/// the record does not carry. `tests/agents.rs` holds it equal to the table.
#[derive(Debug, PartialEq, Eq)]
pub struct AgentHooks {
    pub id: &'static str,
    pub name: &'static str,
    pub status: &'static str,
    pub dialect: &'static str,
    pub why: &'static str,
    pub look_in: &'static str,
}

include!(concat!(env!("OUT_DIR"), "/agent_hooks.rs"));

/// The levels of Council in an agent, strongest first.
pub const LEVELS: [&str; 4] = ["hooks", "mcp", "skill", "rules"];

const KINDS: [&str; 4] = ["cli", "desktop", "ide", "extension"];
pub const SYSTEMS: [&str; 3] = ["linux", "macos", "windows"];
const DIALECTS: [&str; 17] = [
    "amp",
    "antigravity",
    "claude",
    "cline",
    "crush",
    "cursor",
    "dsh",
    "gemini",
    "goose",
    "grok",
    "hermes",
    "kilo",
    "openclaw",
    "opencode",
    "own",
    "pi",
    "unknown",
];

/// Every way the table falls short of a complete record, each naming its agent; none for a
/// complete table.
pub fn problems(text: &str) -> Vec<String> {
    let table: Value = match serde_json::from_str(text) {
        Ok(table) => table,
        Err(error) => return vec![format!("the table is not JSON: {error}")],
    };
    let mut found = Vec::new();
    if table["schema"] != 1 {
        found.push("the table's schema is not 1".to_owned());
    }
    let Some(agents) = table["agents"]
        .as_array()
        .filter(|agents| !agents.is_empty())
    else {
        found.push("the table lists no agents".to_owned());
        return found;
    };
    let mut ids = BTreeSet::new();
    for agent in agents {
        let id = agent["id"].as_str().unwrap_or("<no id>");
        if !ids.insert(id) {
            found.push(format!("{id}: listed twice"));
        }
        found.extend(
            agent_problems(agent)
                .into_iter()
                .map(|problem| format!("{id}: {problem}")),
        );
    }
    found.extend(crate::agents_install::installed_by_problems(agents));
    found
}

fn agent_problems(agent: &Value) -> Vec<String> {
    let mut found = Vec::new();
    if !agent["id"].as_str().is_some_and(is_id) {
        found.push("id must be lowercase letters, digits and dashes".to_owned());
    }
    if !is_text(&agent["name"]) {
        found.push("name is missing".to_owned());
    }
    if !agent["kind"]
        .as_str()
        .is_some_and(|kind| KINDS.contains(&kind))
    {
        found.push(format!("kind must be one of {KINDS:?}"));
    }
    found.extend(detect_problems(&agent["detect"]));
    found.extend(platform_problems(&agent["platforms"]));
    for field in ["min_version", "headless"] {
        if !(agent[field].is_null() || is_text(&agent[field])) {
            found.push(format!("{field} is text, or null when not known"));
        }
    }
    if strings(&agent["sources"]).is_none_or(|sources| sources.is_empty()) {
        found.push("sources: name at least one".to_owned());
    }
    found.extend(level_problems(&agent["levels"]));
    found.extend(crate::agents_install::install_problems(agent));
    found
}

fn detect_problems(detect: &Value) -> Vec<String> {
    let binaries = strings(&detect["binaries"]);
    let dirs = detect["dirs"].as_array();
    let mut found = Vec::new();
    if binaries.is_none() || dirs.is_none() {
        found.push("detect needs binaries and dirs, each a list".to_owned());
    } else if binaries.is_some_and(|b| b.is_empty()) && dirs.is_some_and(Vec::is_empty) {
        found.push("detect names no binary and no directory, so it can never be found".to_owned());
    }
    for dir in dirs.into_iter().flatten() {
        found.extend(detect_dir_problem(dir));
    }
    found
}

/// A directory the agent is found by: a place, or `{"place": …, "holding": [names]}` for a directory
/// that counts only when it holds one of the names — where another program writes into it too.
fn detect_dir_problem(dir: &Value) -> Option<String> {
    let Some(held) = dir.get("holding") else {
        return (!is_place(dir))
            .then(|| "detect: every directory is a path, or one per system".to_owned());
    };
    let keys_known = dir
        .as_object()
        .is_some_and(|fields| fields.keys().all(|key| key == "place" || key == "holding"));
    if !keys_known || !is_place(&dir["place"]) {
        return Some(
            "detect: a directory with holding names its place, and nothing else".to_owned(),
        );
    }
    let names = strings(held).unwrap_or_default();
    let plain = |name: &&str| {
        !name.is_empty() && *name != "." && *name != ".." && !name.contains(['/', '\\'])
    };
    (names.is_empty() || !names.iter().all(plain)).then(|| {
        "detect: holding lists the names of entries of the directory itself, at least one"
            .to_owned()
    })
}

fn platform_problems(platforms: &Value) -> Vec<String> {
    if platforms == "unknown" {
        return Vec::new();
    }
    match strings(platforms) {
        Some(list) if !list.is_empty() && list.iter().all(|system| SYSTEMS.contains(system)) => {
            Vec::new()
        }
        _ => vec![format!(
            "platforms: a list from {SYSTEMS:?}, or \"unknown\""
        )],
    }
}

fn level_problems(levels: &Value) -> Vec<String> {
    let Some(given) = levels.as_object() else {
        return vec!["levels is missing".to_owned()];
    };
    let mut found: Vec<String> = LEVELS
        .iter()
        .filter_map(|name| match given.get(*name) {
            None => Some(format!("levels: {name} has no record")),
            Some(level) => level_problem(name, level),
        })
        .collect();
    let extra: Vec<&String> = given
        .keys()
        .filter(|key| !LEVELS.contains(&key.as_str()))
        .collect();
    if !extra.is_empty() {
        found.push(format!(
            "levels: {extra:?} are not levels; the levels are {LEVELS:?}"
        ));
    }
    found
}

fn level_problem(name: &str, level: &Value) -> Option<String> {
    match level["status"].as_str() {
        Some("supported") => supported_problem(name, level),
        Some("absent") => (!is_text(&level["why"]))
            .then(|| format!("levels: {name} is absent and does not say why")),
        Some("unknown") => (!is_text(&level["look_in"]))
            .then(|| format!("levels: {name} is unknown and needs look_in, where to find out")),
        _ => Some(format!(
            "levels: {name}'s status must be supported, absent or unknown"
        )),
    }
}

fn supported_problem(name: &str, level: &Value) -> Option<String> {
    if !is_place(&level["place"]) {
        return Some(format!("levels: {name} is supported and needs a place"));
    }
    if name != "hooks" {
        return None;
    }
    match level["dialect"].as_str() {
        Some(dialect) if !DIALECTS.contains(&dialect) => {
            Some(format!("levels: hooks dialect must be one of {DIALECTS:?}"))
        }
        Some("unknown") if !is_text(&level["look_in"]) => {
            Some("levels: hooks of an unknown dialect need look_in".to_owned())
        }
        Some(_) => None,
        None => Some("levels: supported hooks need a dialect".to_owned()),
    }
}

pub(crate) fn is_id(text: &str) -> bool {
    !text.is_empty()
        && text
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

pub(crate) fn is_item(text: &str) -> bool {
    let Some(rest) = text.strip_prefix("HK-") else {
        return false;
    };
    let numbers: Vec<&str> = rest.split('.').collect();
    numbers.len() == 2
        && numbers
            .iter()
            .all(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
}

pub(crate) fn is_text(value: &Value) -> bool {
    value.as_str().is_some_and(|text| !text.trim().is_empty())
}

/// The strings of a list; `None` when it is not a list of strings.
pub fn strings(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

/// A path, or an object naming one path per system it differs on.
pub(crate) fn is_place(value: &Value) -> bool {
    match value {
        Value::String(path) => !path.trim().is_empty(),
        Value::Object(by_system) => {
            !by_system.is_empty()
                && by_system
                    .iter()
                    .all(|(system, path)| SYSTEMS.contains(&system.as_str()) && is_text(path))
        }
        _ => false,
    }
}

/// The table as the program carries it, or its problems. A table with problems is never
/// served: a record that is not whole would be read as a whole one.
pub fn checked() -> Result<Value, Vec<String>> {
    let found = problems(TABLE);
    if found.is_empty() {
        Ok(serde_json::from_str(TABLE).expect("problems() parsed it"))
    } else {
        Err(found)
    }
}

/// `council-hooks agents [--here|--found]`.
pub fn run(env: &Env, args: &[String]) -> i32 {
    let table = match checked() {
        Ok(table) => table,
        Err(found) => {
            for problem in found {
                eprintln!("council-hooks agents: {problem}");
            }
            return 1;
        }
    };
    let system = std::env::consts::OS;
    match args.first().map(String::as_str) {
        None => print!("{TABLE}"),
        Some("--here") => println!("{}", crate::agents_here::here_json(&table, env, system)),
        Some("--found") => print!("{}", crate::agents_here::found_lines(&table, env, system)),
        Some(_) => {
            eprintln!("usage: council-hooks agents [--here|--found]");
            return 1;
        }
    }
    0
}
