//! What the two hooks that drive hook-triggered analysis share — `reanalyze` after a write and
//! `finish-analysis` at the end of a turn: the switch, the digest bash keys their files by, and the
//! age of a marker.
//!
//! What it does not do: hold the list both read (`_projects/changed-<project>`): each names its own
//! use of it, and the list's format is a line per path, which both write and read as plain text.

use std::path::Path;
use std::time::{Duration, SystemTime};

use ring::digest;

use crate::config::Config;
use crate::env::Env;

/// `hook_reanalysis_enabled`: `AI_COUNCIL_REANALYZE_ENABLED`, else `reanalyze_enabled`, default on.
pub fn switched_on(env: &Env, config: &Config) -> bool {
    let value = env
        .get("AI_COUNCIL_REANALYZE_ENABLED")
        .map_or_else(|| config.value("reanalyze_enabled", "true"), str::to_owned);
    value == "true"
}

/// `hook_digest "$text" <hex digits>`: the first `hex` hex digits of the text's SHA-256.
pub fn digest_of(text: &str, hex: usize) -> String {
    let hash = digest::digest(&digest::SHA256, text.as_bytes());
    let all: String = hash.as_ref().iter().map(|b| format!("{b:02x}")).collect();
    all[..hex.min(all.len())].to_owned()
}

/// The marker was touched less than `window` ago.
pub fn touched_within(marker: &Path, window: Duration) -> bool {
    let touched = std::fs::metadata(marker).and_then(|m| m.modified()).ok();
    let age = touched.and_then(|t| SystemTime::now().duration_since(t).ok());
    age.is_some_and(|age| age < window)
}
