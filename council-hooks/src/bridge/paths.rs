//! What git on this machine says about the absolute paths a tool call names, carried beside the
//! call in `params._meta["ai-council/paths"]`. The server cannot find this out: given an absolute path
//! it could only compare the path's end with what it stores
//! (`knowledge/note/620c5d5d4a3a41b987b3235681e7b473`). Which project a repository belongs to is
//! decided there (`mcp_server.caller_paths`); nothing is decided here.
//!
//! Paths are found by shape, not by tool: a string that only looks like a path costs a few git
//! commands and is read by nobody, because nothing in the call is rewritten.

use std::collections::VecDeque;
use std::path::Path;

use serde_json::{Map, Value};

use crate::placement;
use crate::reanalysis::digest_of;

/// Mirrors `ai_council_shared.mcp_config.PATH_FACTS_META`.
pub const PATH_FACTS_META: &str = "ai-council/paths";
/// Each path costs a few git commands inside the agent's call; past this a path goes without facts.
pub const MAX_PATHS_EXPLAINED: usize = 64;
/// No path is longer on any filesystem this runs on; a longer string is text.
pub const MAX_PATH_LENGTH: usize = 4096;

/// The absolute paths among `arguments`, each once, breadth first in the order they appear.
pub fn absolute_paths_in(arguments: &Value) -> Vec<String> {
    let mut found: Vec<String> = Vec::new();
    let mut pending: VecDeque<&Value> = VecDeque::from([arguments]);
    while let Some(value) = pending.pop_front() {
        match value {
            Value::Object(map) => pending.extend(map.values()),
            Value::Array(items) => pending.extend(items.iter()),
            Value::String(text) if looks_like_a_path(text) && !found.contains(text) => {
                found.push(text.clone());
            }
            _ => {}
        }
    }
    found
}

fn looks_like_a_path(text: &str) -> bool {
    text.starts_with('/') && text.chars().count() <= MAX_PATH_LENGTH && !text.contains('\n')
}

/// The facts of one path as they travel: only what is known, the remote as a digest of its identity.
pub fn facts_on_the_wire(path: &str, session_dir: &Path) -> Value {
    let facts = placement::file_facts(Path::new(path), session_dir);
    let remote = if facts.remote.is_empty() {
        String::new()
    } else {
        digest_of(&facts.remote, 16)
    };
    let mut wire = Map::new();
    for (name, value) in [
        ("repo_path", facts.repo_path),
        ("same_repository", facts.same),
        ("remote", remote),
        ("why", facts.why),
    ] {
        if !value.is_empty() {
            wire.insert(name.to_owned(), Value::String(value));
        }
    }
    Value::Object(wire)
}

/// Add to `message` the facts of the paths its `tools/call` arguments name; whether it named any.
pub fn with_path_facts(message: &mut Value, session_dir: &Path) -> bool {
    let Some(params) = tool_call_params(message) else {
        return false;
    };
    let paths = absolute_paths_in(params.get("arguments").unwrap_or(&Value::Null));
    if paths.is_empty() {
        return false;
    }
    let mut facts = Map::new();
    for path in paths.iter().take(MAX_PATHS_EXPLAINED) {
        facts.insert(path.clone(), facts_on_the_wire(path, session_dir));
    }
    let mut meta = match params.remove("_meta") {
        Some(Value::Object(meta)) => meta,
        _ => Map::new(),
    };
    meta.insert(PATH_FACTS_META.to_owned(), Value::Object(facts));
    params.insert("_meta".to_owned(), Value::Object(meta));
    true
}

/// The params object of a `tools/call` message, the only kind that carries paths to explain.
pub fn tool_call_params(message: &mut Value) -> Option<&mut Map<String, Value>> {
    let call = message.as_object_mut()?;
    if call.get("method").and_then(Value::as_str) != Some("tools/call") {
        return None;
    }
    call.get_mut("params")?.as_object_mut()
}
