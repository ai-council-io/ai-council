//! The registry's `install.mcp` record of an agent: the form of Council's MCP entry, the shapes of its
//! optional fields, the bridge's stdio form, the fallback place and the trust item. Each function
//! names what makes a record incomplete; none proves it right (`agents_install.rs` calls them).

use serde_json::Value;

use crate::agents::{is_place, is_text, strings};

pub(crate) fn mcp_shape_problems(entry: &Value) -> Vec<String> {
    let mut found = Vec::new();
    if !matches!(entry["form"].as_str(), Some("http" | "bridge")) {
        found.push("install: mcp form must be http or bridge".to_owned());
    }
    if !(entry["extra"].is_null() || entry["extra"].is_object()) {
        found.push(
            "install: mcp extra is an object of the fields the agent's entries carry".to_owned(),
        );
    }
    for field in [
        "placeholder",
        "url_key",
        "headers_key",
        "token_env_key",
        "note",
        "act",
    ] {
        if !(entry[field].is_null() || is_text(&entry[field])) {
            found.push(format!("install: mcp {field} is text when it is given"));
        }
    }
    found.extend(bridge_and_place_problems(entry));
    found.extend(inherits_problems(entry));
    found.extend(self_update_problems(entry));
    found.extend(stdio_problems(entry));
    found.extend(trust_problems(entry));
    found
}

/// `install.mcp.self_update`: a boolean, only for a bridge — the agent's hooks do not reach every
/// session of it, so the bridge is what keeps the install current in the ones they miss (Claude
/// Desktop's chat has no hooks, and its hooks arrive only where the person uploaded the plugin).
fn self_update_problems(entry: &Value) -> Vec<String> {
    let update = &entry["self_update"];
    if update.is_null() || (update.is_boolean() && entry["form"] == "bridge") {
        return Vec::new();
    }
    vec!["install: mcp self_update is a boolean, only for a bridge".to_owned()]
}

/// `install.mcp.stdio`, how a bridge's entry names its parts in the agent (`pieces/server_bridge.rs`):
/// only a bridge has one; `command_key` and `env_key` are text, `argv` a boolean.
fn stdio_problems(entry: &Value) -> Vec<String> {
    let stdio = &entry["stdio"];
    if stdio.is_null() {
        return Vec::new();
    }
    let fields_ok = stdio.as_object().is_some_and(|fields| {
        fields.iter().all(|(name, value)| match name.as_str() {
            "command_key" | "env_key" => is_text(value),
            "argv" => value.is_boolean(),
            _ => false,
        })
    });
    if entry["form"] == "bridge" && fields_ok {
        return Vec::new();
    }
    vec!["install: mcp stdio is a bridge's {command_key, env_key, argv}".to_owned()]
}

/// `install.mcp.inherits_environment`: a boolean, only for a bridge (whose key it is the bridge reads
/// from the environment the agent hands it), and not beside a `placeholder` — an agent either expands a
/// variable in the bridge's `env` or leaves the key to the bridge.
fn inherits_problems(entry: &Value) -> Vec<String> {
    let inherits = &entry["inherits_environment"];
    if inherits.is_null() {
        return Vec::new();
    }
    if inherits.is_boolean() && entry["form"] == "bridge" && entry["placeholder"].is_null() {
        return Vec::new();
    }
    vec![
        "install: mcp inherits_environment is a boolean, only for a bridge, and not beside a placeholder"
            .to_owned(),
    ]
}

/// `install.mcp.no_environment` (text, and only for a bridge, which reads its key from its
/// environment) and `install.mcp.fallback_place` (a place, or a list of places in the agent's order).
fn bridge_and_place_problems(entry: &Value) -> Vec<String> {
    let mut found = Vec::new();
    let why = &entry["no_environment"];
    if !(why.is_null() || (is_text(why) && entry["form"] == "bridge")) {
        found.push(
            "install: mcp no_environment is text, and only a bridge, which reads its key from its \
             environment, needs it"
                .to_owned(),
        );
    }
    let fallback = &entry["fallback_place"];
    let places_ok = match fallback {
        Value::Null => true,
        Value::Array(places) => !places.is_empty() && places.iter().all(is_place),
        place => is_place(place),
    };
    if !places_ok {
        found.push(
            "install: mcp fallback_place is a place or a list of places, when it is given"
                .to_owned(),
        );
    }
    found
}

/// `install.mcp.trust`, Council's server trusted by an item of its own in a list the agent reads
/// (`install/pieces/trust.rs`): an entry of an array of tables in the agent's TOML MCP settings
/// (`format: toml`, the item a table of strings), or an item of an array in the JSON file `place`
/// (`format: json`); `key` is the list's path.
fn trust_problems(entry: &Value) -> Vec<String> {
    let trust = &entry["trust"];
    if trust.is_null() {
        return Vec::new();
    }
    let key_ok = strings(&trust["key"]).is_some_and(|parts| !parts.is_empty());
    let shape_ok = match trust["format"].as_str() {
        Some("toml") => {
            trust["place"].is_null()
                && trust["item"]
                    .as_object()
                    .is_some_and(|item| !item.is_empty() && item.values().all(Value::is_string))
        }
        Some("json") => is_place(&trust["place"]) && !trust["item"].is_null(),
        _ => false,
    };
    if key_ok && shape_ok {
        return Vec::new();
    }
    vec![
        "install: mcp trust is {format: toml, key, item: a table of strings} in the agent's MCP \
         settings, or {format: json, place, key, item}"
            .to_owned(),
    ]
}
