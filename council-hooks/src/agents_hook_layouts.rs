//! The layout of an agent's hook file in the registry (`install.hooks.layout`) and the fields that go
//! with it — read by `agents_install` for every agent's `install.hooks`; the layouts themselves are
//! written by `install/pieces/json_hook_layouts.rs`.

use serde_json::Value;

use crate::agents::{is_text, strings};

/// A JSON layout: Claude Code's groups (none given), `handlers` with the `version` the file carries
/// and no matcher, `entry` — Council's own member of the agent's file, named — `flat`, handlers
/// carrying their own matcher, `top`, Claude Code's groups at the top of the agent's own file, or
/// `list`, one list of hooks in a file of Council's own with the `version` the agent reads; and a
/// `guard` is text written after each command.
pub(crate) fn json_layout_problems(entry: &Value, yaml: bool) -> Vec<String> {
    let mut found = Vec::new();
    if !layout_ok(entry, yaml) {
        found.push(
            "install: hooks layout is none (Claude Code's groups), handlers (a version, no matcher), \
             entry (the name of Council's member of the agent's JSON file), flat (a matcher on each handler), \
             top (Claude Code's groups at the top of the agent's own file) or list (one list of hooks in a \
             file of Council's own, with the version the agent reads)"
                .to_owned(),
        );
    }
    if !(entry["guard"].is_null() || (!yaml && is_text(&entry["guard"]))) {
        found.push("install: hooks guard is text written after a JSON hook's command".to_owned());
    }
    found
}

/// The entry's layout and the fields that go with it, as `json_layout_problems` names them.
fn layout_ok(entry: &Value, yaml: bool) -> bool {
    let matchers = entry["rows"]
        .as_array()
        .is_some_and(|rows| rows.iter().any(|row| !row["matcher"].is_null()));
    match entry["layout"].as_str() {
        None => entry["layout"].is_null() && entry["entry"].is_null() && entry["version"].is_null(),
        Some("handlers") => !yaml && entry["version"].is_number() && !matchers,
        Some("entry") => !yaml && is_text(&entry["entry"]) && entry["file"].is_null(),
        Some("flat") => !yaml && entry["entry"].is_null() && entry["version"].is_null(),
        Some("top") => {
            !yaml
                && entry["entry"].is_null()
                && entry["version"].is_null()
                && entry["file"].is_null()
        }
        Some("list") => {
            !yaml
                && is_text(&entry["version"])
                && is_text(&entry["file"])
                && entry["entry"].is_null()
        }
        Some(_) => false,
    }
}

/// A file whose events stand at its top is one the agent reads whole or not at all — Factory Droid
/// drops it for one event it does not know (1.25.0, HK-7.35) — so every row's event is one of the
/// agent's `levels.hooks.events`.
pub(crate) fn top_events_problem(entry: &Value, levels: &Value) -> Option<String> {
    if entry["layout"] != "top" && levels["hooks"]["format"] != "toml" {
        return None;
    }
    let known = strings(&levels["hooks"]["events"]).unwrap_or_default();
    let rows = entry["rows"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let all_known = !known.is_empty()
        && rows.iter().all(|row| {
            row["event"]
                .as_str()
                .is_some_and(|event| known.contains(&event))
        });
    (!all_known).then(|| {
        "install: hooks rows of the top layout or in TOML run on events of levels.hooks.events only — \
         the agent drops a file that names another"
            .to_owned()
    })
}
