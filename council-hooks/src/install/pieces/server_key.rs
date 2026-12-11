//! The key Council's own MCP entry holds, read back so that a run without a key keeps it — in either
//! form the entry was written in (`server.rs`): an `http` entry's `Authorization` header or the bridge's
//! variables. A variable the entry names (`${…}`, `{env:…}`) is not a key and is never kept.

use serde_json::{Map, Value};

/// The bridge's key in its entry's variables (`bridge::run` reads it from its environment).
pub(super) const BRIDGE_TOKEN: &str = "AI_COUNCIL_MCP_TOKEN";

/// The key in Council's own remote entry — not a variable it names — so a run without one keeps it.
pub(super) fn http_token_in(entry: &Value, headers_key: &str) -> String {
    let value = entry[headers_key]["Authorization"]
        .as_str()
        .unwrap_or_default();
    a_key(value.strip_prefix("Bearer ").unwrap_or_default())
}

/// The key Council's own entry holds, whichever form it was written in: the bridge's variables, or
/// the `Authorization` of a remote entry — each under whatever name the agent gives the field (`env`,
/// opencode's `environment`, Goose's `envs`; `headers`, Codex's `http_headers`). The registry no
/// longer names the headers of an agent it has since moved onto the bridge.
pub(super) fn key_in(entry: &Value) -> String {
    let empty = Map::new();
    let members = || entry.as_object().unwrap_or(&empty).values();
    let bridge = members()
        .filter_map(|member| member[BRIDGE_TOKEN].as_str())
        .map(a_key)
        .find(|key| !key.is_empty());
    let remote = || {
        members()
            .filter_map(|member| member["Authorization"].as_str())
            .filter_map(|value| value.strip_prefix("Bearer "))
            .map(a_key)
            .find(|key| !key.is_empty())
    };
    bridge.or_else(remote).unwrap_or_default()
}

/// `token` when it is a key, `""` when it is a variable the agent expands.
fn a_key(token: &str) -> String {
    if token.starts_with("${") || token.starts_with("{env:") {
        String::new()
    } else {
        token.to_owned()
    }
}
