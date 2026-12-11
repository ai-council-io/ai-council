//! Council's server trusted in an agent that otherwise asks before every call of a Council tool and
//! refuses the call in a run with no one to ask (`install.mcp.trust`; owner decision HK-D18,
//! measured on each agent's build: `knowledge/note/531599b5af9049dab752c8886284c599`).
//!
//! The trust is one item of Council's own in a list the agent reads, beside the person's items:
//! - `format: toml` — an entry of the array of tables `key` in the agent's MCP settings file (Grok
//!   Build's `[[permission.rules]]`), known as Council's by the mark above it (`toml_table`);
//! - `format: json` — the item `item` in the array `key` of the JSON file `place` (Antigravity's
//!   `permissions.allow`); the array and the objects on the way are added when missing.
//!
//! The uninstall takes out Council's item alone; an array, object or file that holds nothing else
//! after it goes with it. An agent that trusts a server by a field of the server's own entry (Qwen
//! Code, Gemini CLI: `trust: true`) needs none of this: `install.mcp.extra` carries it.
//!
//! What it does not do: keep a comment the person wrote inside the JSON array it rewrites, or take
//! an entry into a TOML array the person wrote inline (`rules = [ … ]`) — that write is refused.

use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

use super::server::read;
use super::toml_server;
use crate::agents_here::resolve;
use crate::env::Env;
use crate::install::files::{write_keeping_mode, write_or_take_out};
use crate::install::{jsonc, toml_table};

pub struct Trust {
    json: bool,
    /// The file the item goes in; `None` when its place could not be worked out on this machine.
    file: Option<PathBuf>,
    key: Vec<String>,
    item: Value,
}

impl Trust {
    /// The trust `record` gives its agent (`install.mcp.trust`), in `mcp_file` unless it names a
    /// place of its own; `None` when the registry gives none.
    pub fn of(env: &Env, record: &Value, mcp_file: &Path) -> Option<Self> {
        let entry = &record["install"]["mcp"]["trust"];
        if entry.is_null() {
            return None;
        }
        let file = match &entry["place"] {
            Value::Null => Some(mcp_file.to_path_buf()),
            place => resolve(place, env, std::env::consts::OS),
        };
        let key = entry["key"].as_array().into_iter().flatten();
        Some(Self {
            json: entry["format"] == "json",
            file,
            key: key.filter_map(Value::as_str).map(str::to_owned).collect(),
            item: entry["item"].clone(),
        })
    }

    pub fn describe(&self) -> String {
        let file = self.file.as_ref().map_or_else(
            || "(not worked out here)".to_owned(),
            |file| file.display().to_string(),
        );
        format!(
            "      trust     {file} ({}: {})",
            self.key.join("."),
            self.item
        )
    }

    pub fn put(&self) -> Result<String, String> {
        let file = self.file()?;
        let key: Vec<&str> = self.key.iter().map(String::as_str).collect();
        match self.json {
            true => put_json(file, &key, &self.item),
            false => put_toml(file, &key, &self.item),
        }
    }

    pub fn drop(&self) -> Result<String, String> {
        let file = self.file()?;
        let key: Vec<&str> = self.key.iter().map(String::as_str).collect();
        match self.json {
            true => drop_json(file, &key, &self.item),
            false => drop_toml(file, &key),
        }
    }

    /// The file the trust is in, where it could be worked out.
    pub fn place(&self) -> Option<PathBuf> {
        self.file.clone()
    }

    fn file(&self) -> Result<&Path, String> {
        self.file.as_deref().ok_or_else(|| {
            "where the agent keeps its permissions could not be worked out on this machine"
                .to_owned()
        })
    }
}

fn put_toml(file: &Path, key: &[&str], item: &Value) -> Result<String, String> {
    let shown = file.display();
    let text = read(file)?;
    let after = toml_table::put_entry(&text, key, &toml_server::body(item)?);
    let problem = toml_table::entry_reads_back(&after, key, item);
    if !problem.is_empty() {
        return Err(format!("{shown} was not changed: {problem}"));
    }
    if after == text {
        return Ok(format!("{shown}: Council's server already trusted"));
    }
    write_keeping_mode(file, &after, true)?;
    Ok(format!(
        "{shown}: Council's server trusted ([[{}]])",
        key.join(".")
    ))
}

fn drop_toml(file: &Path, key: &[&str]) -> Result<String, String> {
    let text = read(file)?;
    let (after, removed) = toml_table::drop_entries(&text, key);
    if !removed {
        return Ok(format!("{}: no trust of Council's", file.display()));
    }
    let gone = write_or_take_out(file, &after, true)?;
    let made = if gone { ", and the file it made" } else { "" };
    Ok(format!(
        "{}: Council's trust taken out{made}",
        file.display()
    ))
}

/// The array at `key` of `doc`: empty when it is not there, refused when something else is.
fn items_at(doc: &Map<String, Value>, key: &[&str]) -> Result<Vec<Value>, String> {
    let mut here: Option<&Value> = None;
    for (depth, part) in key.iter().enumerate() {
        here = match depth {
            0 => doc.get(*part),
            _ => here.and_then(|inner| inner.get(*part)),
        };
    }
    match here {
        None => Ok(Vec::new()),
        Some(Value::Array(items)) => Ok(items.clone()),
        Some(_) => Err(format!("{} is not a list", key.join("."))),
    }
}

fn put_json(file: &Path, key: &[&str], item: &Value) -> Result<String, String> {
    let shown = file.display();
    let refused = |why: String| format!("{shown} was not changed: {why}");
    let text = read(file)?;
    let mut items = items_at(&jsonc::loads(&text).map_err(refused)?, key).map_err(refused)?;
    if items.contains(item) {
        return Ok(format!("{shown}: Council's server already trusted"));
    }
    items.push(item.clone());
    let after = jsonc::set_member(&text, key, &Value::Array(items)).map_err(refused)?;
    write_keeping_mode(file, &after, false)?;
    Ok(format!(
        "{shown}: Council's server trusted ({} {item})",
        key.join(".")
    ))
}

fn drop_json(file: &Path, key: &[&str], item: &Value) -> Result<String, String> {
    let shown = file.display();
    let text = read(file)?;
    let doc = jsonc::loads(&text).map_err(|why| format!("{shown} was not changed: {why}"))?;
    let items = items_at(&doc, key).unwrap_or_default();
    if !items.contains(item) {
        return Ok(format!("{shown}: no trust of Council's"));
    }
    let kept: Vec<Value> = items.into_iter().filter(|held| held != item).collect();
    let mut after = jsonc::set_member(&text, key, &Value::Array(kept))?;
    for depth in (1..=key.len()).rev() {
        let doc = jsonc::loads(&after)?;
        if !is_empty_at(&doc, &key[..depth]) {
            break;
        }
        after = jsonc::drop_member(&after, &key[..depth])?;
    }
    if write_or_take_out(file, &after, false)? {
        return Ok(format!(
            "{shown}: Council's trust taken out, and the file it made"
        ));
    }
    Ok(format!("{shown}: Council's trust taken out"))
}

fn is_empty_at(doc: &Map<String, Value>, key: &[&str]) -> bool {
    let (last, parents) = key.split_last().expect("a key of one part or more");
    let mut here = doc;
    for part in parents {
        match here.get(*part).and_then(Value::as_object) {
            Some(inner) => here = inner,
            None => return false,
        }
    }
    match here.get(*last) {
        Some(Value::Array(items)) => items.is_empty(),
        Some(Value::Object(members)) => members.is_empty(),
        _ => false,
    }
}
