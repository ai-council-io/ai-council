//! Council's MCP entry in an agent's YAML settings — goose's `extensions`, Hermes' `mcp_servers` —:
//! the same entry the JSON targets get, in the form the registry gives (Goose's bridge, Hermes' remote
//! server), written as YAML lines under one top-level key and set or taken out line by line
//! (`yaml_block`), every other line as the person left it. Strings and lists are written as JSON (a
//! JSON string or array is YAML), objects as indented blocks.
//!
//! What it does not do: read a key that the agent rewrote in a form other than a quoted or plain
//! `Authorization: Bearer …` or `AI_COUNCIL_MCP_TOKEN: …` line.

use serde_json::{json, Map, Value};

use super::server::{read, Server, SERVER};
use crate::env::Env;
use crate::install::files::{write_keeping_mode, write_or_take_out};
use crate::install::yaml_block;

pub fn put(server: &Server, env: &Env, url: &str, token: &str) -> Result<String, String> {
    let config = server.config.display();
    let text = read(&server.config)?;
    let refused = |why: String| format!("{config}: {why}; it was not changed");
    let ours = yaml_block::child_lines(&text, server.parent(), SERVER)
        .map_err(refused)?
        .map(|lines| kept_key(&lines));
    let entry = server.entry(env, url, token, ours.as_ref())?;
    let body = lines(entry.as_object().unwrap_or(&Map::new()));
    let after = yaml_block::put_child(&text, server.parent(), SERVER, &body).map_err(refused)?;
    if after == text {
        return Ok(format!("{config}: already as Council writes it"));
    }
    write_keeping_mode(&server.config, &after, true)?;
    Ok(format!("{config}: the {SERVER} server written"))
}

pub fn drop(server: &Server) -> Result<String, String> {
    let config = server.config.display();
    let text = read(&server.config)?;
    let after = yaml_block::drop_child(&text, server.parent(), SERVER)
        .map_err(|why| format!("{config}: {why}; it was not changed"))?;
    if after == text {
        return Ok(format!("{config}: no {SERVER} server"));
    }
    let gone = write_or_take_out(&server.config, &after, true)?;
    let file = if gone {
        ", and the file, which held nothing else"
    } else {
        ""
    };
    Ok(format!("{config}: the {SERVER} server taken out{file}"))
}

/// Council's own block read back as far as its key goes — a remote entry's `Authorization` header or
/// the bridge's `AI_COUNCIL_MCP_TOKEN`, quoted as Council writes it or plain as the agent may rewrite
/// it — so a run without a key keeps it.
fn kept_key(lines: &[String]) -> Value {
    let value = |wanted: &str| {
        let found = lines.iter().find_map(|line| {
            let (name, value) = line.trim().split_once(':')?;
            (name == wanted).then(|| value.trim().to_owned())
        });
        found.map_or_else(String::new, |value| {
            if value.starts_with('"') {
                serde_json::from_str::<String>(&value).unwrap_or_default()
            } else {
                value.trim_matches('\'').to_owned()
            }
        })
    };
    json!({"headers": {"Authorization": value("Authorization")},
           "env": {"AI_COUNCIL_MCP_TOKEN": value("AI_COUNCIL_MCP_TOKEN")}})
}

/// `entry` as the lines of a YAML mapping, relative to the entry's own indentation.
pub(super) fn lines(entry: &Map<String, Value>) -> Vec<String> {
    let mut out = Vec::new();
    for (name, value) in entry {
        let name = key(name);
        match value {
            Value::Object(inner) if !inner.is_empty() => {
                out.push(format!("{name}:"));
                out.extend(lines(inner).into_iter().map(|line| format!("  {line}")));
            }
            other => out.push(format!("{name}: {other}")),
        }
    }
    out
}

/// A mapping key, bare when YAML reads it as written, JSON-quoted otherwise.
fn key(name: &str) -> String {
    let bare = !name.is_empty()
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-');
    if bare {
        name.to_owned()
    } else {
        Value::from(name).to_string()
    }
}
