//! Council's MCP entry in an agent's TOML settings — Codex's and Grok Build's `config.toml` —: the
//! same entry the JSON targets get in the form the registry gives the agent (`http`, or the hook
//! program's stdio `bridge`), written as Council's own `[<key>.ai-council]` table at the end of the
//! file (`toml_table`) and read back by a TOML reader before the file is written; every other byte
//! stays where the person left it. A string is a TOML basic string, a list of strings (the bridge's
//! `args`) a TOML array, a table of strings (headers, the bridge's `env`) an inline table.
//!
//! Codex also gets a marked default for MCP catalog refresh if the user has not set it.
//! What it does not do: keep anything a person wrote inside Council's own server table.

use serde_json::{Map, Value};

use super::server::{read, Server};
use crate::env::Env;
use crate::install::files::{write_keeping_mode, write_or_take_out};
use crate::install::toml_table;

pub fn put(server: &Server, env: &Env, url: &str, token: &str) -> Result<String, String> {
    let config = server.config.display();
    let text = read(&server.config)?;
    let path = server.table_path();
    let ours = toml_table::read_table(&text, &path).map(Value::Object);
    let entry = server.entry(env, url, token, ours.as_ref())?;
    let refused = |why: String| format!("{config} was not changed: {why}");
    let prepared = if server.codex {
        toml_table::enable_codex_mcp_refresh(&text).map_err(refused)?
    } else {
        text.clone()
    };
    let after = toml_table::put_table(&prepared, &path, &body(&entry)?).map_err(refused)?;
    let problem = toml_table::reads_back(&after, &path, &entry);
    if !problem.is_empty() {
        return Err(refused(problem));
    }
    let said = if after == text && server.config.is_file() {
        format!("{config}: already as Council writes it")
    } else {
        write_keeping_mode(&server.config, &after, true)?;
        format!("{config}: the {} server written", super::server::SERVER)
    };
    Ok(match server.names_the_variable(&entry) {
        Some(note) => format!("{said}{note}"),
        None => said,
    })
}

pub fn drop(server: &Server) -> Result<String, String> {
    let config = server.config.display();
    let text = read(&server.config)?;
    let (after, removed) = toml_table::drop_table(&text, &server.table_path());
    let clean = if server.codex {
        toml_table::drop_codex_mcp_refresh(&after)
    } else {
        after.clone()
    };
    if !removed && clean == text {
        return Ok(format!("{config}: no {} server", super::server::SERVER));
    }
    let gone = write_or_take_out(&server.config, &clean, true)?;
    Ok(format!(
        "{config}: the {} server taken out{}",
        super::server::SERVER,
        if gone {
            ", and the file, which held nothing else"
        } else {
            ""
        }
    ))
}

/// `entry` as the lines of its table: `name = "…"` for a string, `name = ["…"]` for a list of
/// strings, `name = { … }` for a table of strings.
pub(super) fn body(entry: &Value) -> Result<Vec<String>, String> {
    let empty = Map::new();
    let pairs = entry.as_object().unwrap_or(&empty);
    pairs
        .iter()
        .map(|(name, value)| Ok(format!("{} = {}", toml_table::key(name), rendered(value)?)))
        .collect()
}

fn rendered(value: &Value) -> Result<String, String> {
    match value {
        Value::String(text) => Ok(toml_table::basic_string(text)),
        Value::Array(items) => {
            let texts: Option<Vec<String>> = items
                .iter()
                .map(|item| item.as_str().map(toml_table::basic_string))
                .collect();
            texts
                .map(|texts| format!("[{}]", texts.join(", ")))
                .ok_or_else(|| "an entry the registry gives holds a list of non-strings".to_owned())
        }
        Value::Object(inner) => {
            let pairs: Option<Vec<(&str, &str)>> = inner
                .iter()
                .map(|(name, value)| value.as_str().map(|text| (name.as_str(), text)))
                .collect();
            pairs
                .map(|pairs| toml_table::inline_table(&pairs))
                .ok_or_else(|| {
                    "an entry the registry gives holds a table of non-strings".to_owned()
                })
        }
        other => Err(format!(
            "an entry the registry gives holds {other}, which is not written as TOML"
        )),
    }
}
