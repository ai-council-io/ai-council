//! The person's `config.json` edits carried across a download update. The package is replaced whole,
//! but `config.json` is part of it AND holds what the person set, so the question is "which keys did
//! the person change?" — answered by evidence: the packaged defaults the PREVIOUS install shipped are
//! kept beside the package (`.ai-council-hooks-config.packaged.json`), and a key whose value in the
//! person's copy differs from those defaults, or is absent from them, is theirs and is carried onto
//! the fresh copy. Every other key takes the fresh packaged value, so upstream defaults still arrive.
//!
//! `LEGACY_USER_KEYS` is the fallback for an install older than that snapshot: with no packaged
//! defaults on disk there is no other evidence, and it applies once — the same install writes the
//! snapshot. Values are compared as JSON values: `1` and `1.0` differ here, where Python's
//! `config_merge.py` held them equal; either way the person's value is what is kept.

use std::fs;
use std::path::Path;

use serde_json::{Map, Value};

use super::files::{pretty, write_replacing};

const LEGACY_USER_KEYS: [&str; 10] = [
    "api_url",
    "api_token",
    "mcp_url",
    "projects",
    "self_update_interval_hours",
    "kb_gate_enabled",
    "kb_gate_max_denials",
    "recall_enabled",
    "recall_threshold",
    "recall_depth",
];

/// Retired 2026-10-09, when self-update began checking on every session start. Its one value that
/// still means something is 0 — "never update" — and it becomes `self_update_enabled: false`; the
/// key itself is never carried, since nothing reads it.
const RETIRED_UPDATE_INTERVAL: &str = "self_update_interval_hours";
const UPDATE_SWITCH: &str = "self_update_enabled";

fn object(text: &[u8]) -> Option<Map<String, Value>> {
    match serde_json::from_slice(text).ok()? {
        Value::Object(map) => Some(map),
        _ => None,
    }
}

/// Whether a retired interval switched self-update off, read as the bash hook read it: only an
/// integer 0 or a string of zeros did — not `false`, not `"0.0"`.
fn meant_never(interval: &Value) -> bool {
    match interval {
        Value::Number(number) => number.as_u64() == Some(0) || number.as_i64() == Some(0),
        Value::String(text) => !text.is_empty() && text.bytes().all(|b| b == b'0'),
        _ => false,
    }
}

fn user_keys(old: &Map<String, Value>, packaged: Option<&Map<String, Value>>) -> Vec<String> {
    match packaged {
        None => LEGACY_USER_KEYS
            .iter()
            .filter(|key| old.contains_key(**key))
            .map(|key| (*key).to_owned())
            .collect(),
        Some(defaults) => old
            .iter()
            .filter(|(key, value)| defaults.get(*key) != Some(value))
            .map(|(key, _)| key.clone())
            .collect(),
    }
}

/// The person's changes from `old` laid over `fresh`; `true` when `fresh` changed.
pub fn merged(
    old: &Map<String, Value>,
    packaged: Option<&Map<String, Value>>,
    fresh: &mut Map<String, Value>,
) -> bool {
    let keys = user_keys(old, packaged);
    let mut changed = false;
    for key in keys.iter().filter(|key| *key != RETIRED_UPDATE_INTERVAL) {
        if fresh.get(key) != old.get(key) {
            fresh.insert(key.clone(), old[key].clone());
            changed = true;
        }
    }
    let switched_off = keys.iter().any(|key| key == RETIRED_UPDATE_INTERVAL)
        && !keys.iter().any(|key| key == UPDATE_SWITCH)
        && meant_never(&old[RETIRED_UPDATE_INTERVAL])
        && fresh.get(UPDATE_SWITCH) != Some(&Value::Bool(false));
    if switched_off {
        fresh.insert(UPDATE_SWITCH.to_owned(), Value::Bool(false));
        changed = true;
    }
    changed
}

/// `config_merge.py old packaged new`: rewrites `new` when the person's copy `old` carries a change.
/// An absent or unreadable old copy or fresh file changes nothing.
pub fn merge(old: &[u8], packaged: Option<&[u8]>, new: &Path) -> Result<bool, String> {
    let Some(old) = object(old) else {
        return Ok(false);
    };
    let Some(mut fresh) = fs::read(new).ok().as_deref().and_then(object) else {
        return Ok(false);
    };
    let packaged = packaged.and_then(object);
    if !merged(&old, packaged.as_ref(), &mut fresh) {
        return Ok(false);
    }
    write_replacing(new, &pretty(&Value::Object(fresh)))?;
    Ok(true)
}

#[cfg(test)]
#[path = "config_merge_tests.rs"]
mod tests;
