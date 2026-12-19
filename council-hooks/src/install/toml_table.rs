//! Council's table in a TOML settings file a person keeps — Codex's, Grok Build's and Kimi Code's `config.toml`:
//! render it, put it in, and take it out again with every other byte left where it was. A port of
//! `codex_toml.py`'s splicing, which the hook installer ran before HK-D16 and the task bridge
//! (`claude_bridge.codex_toml`) still renders whole files with.
//!
//! A table is found by its header line; lines inside a multi-line string are passed over; a table
//! written any other way — a dotted key, an inline table — is refused rather than edited. Before a
//! file is written, the result is read back by a real TOML reader (the `toml` crate) and the table
//! compared with what was meant.
//!
//! An entry of Council's own in an array of tables the person shares (`[[permission.rules]]`,
//! `[[hooks]]`) is known by the mark above its header, or by what it holds where the caller says how
//! (a hook whose command runs Council's program) — never by the header: the person's entries stay.
//!
//! What it does not do: keep a person's comments or blank lines INSIDE Council's own table, which
//! is Council's and rewritten whole; or edit any table but the one at the given path. An array the
//! person wrote inline (`rules = [ … ]`) cannot take an entry by header — the file then does not
//! read back, and the write is refused.

use serde_json::{Map, Value};
use toml::de::{DeTable, DeValue};

/// The line Council writes above its table, and by which it knows the table is its own.
pub const MARK: &str =
    "# Written by AI Council's hook installer; its --uninstall takes this table out.";

/// `value` as a TOML basic string (toml.io v1.0.0 §6): the named escapes, else `\uXXXX`.
pub fn basic_string(value: &str) -> String {
    let mut out = String::from("\"");
    for ch in value.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '"' => out.push_str("\\\""),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 || c as u32 == 0x7F => {
                out.push_str(&format!("\\u{:04X}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn is_bare(name: &str) -> bool {
    !name.is_empty()
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

/// `name` as a TOML key: bare when it may be, quoted otherwise.
pub fn key(name: &str) -> String {
    if is_bare(name) {
        name.to_owned()
    } else {
        basic_string(name)
    }
}

/// A TOML inline table of strings, keys in sorted order so the bytes do not move.
pub fn inline_table(pairs: &[(&str, &str)]) -> String {
    let mut sorted = pairs.to_vec();
    sorted.sort_by(|a, b| a.0.cmp(b.0));
    let body: Vec<String> = sorted
        .iter()
        .map(|(name, value)| format!("{} = {}", key(name), basic_string(value)))
        .collect();
    if body.is_empty() {
        "{}".to_owned()
    } else {
        format!("{{ {} }}", body.join(", "))
    }
}

/// The header line of the standard table at `path`.
pub fn header(path: &[&str]) -> String {
    let parts: Vec<String> = path.iter().map(|part| key(part)).collect();
    format!("[{}]", parts.join("."))
}

/// `text` with Council's table at `path` holding `body` — once, at the end.
///
/// A table already at `path` (and every table under it) is taken out first, so a second put is the
/// first one again. Refused, naming the lines, when `path` is also written some other way: a header
/// beside such a line makes a file the agent refuses.
pub fn put_table(text: &str, path: &[&str], body: &[String]) -> Result<String, String> {
    let clashes = other_definitions(text, path);
    if !clashes.is_empty() {
        let lines: Vec<String> = clashes.iter().map(usize::to_string).collect();
        return Err(format!(
            "{} is also written outside a table header (line {})",
            path.join("."),
            lines.join(", ")
        ));
    }
    let (mut kept, _) = drop_table(text, path);
    if !kept.is_empty() && !kept.ends_with('\n') {
        kept.push('\n');
    }
    let mut lines = vec![MARK.to_owned(), header(path)];
    lines.extend(body.iter().cloned());
    Ok(format!("{kept}{}\n", lines.join("\n")))
}

/// `text` without the tables at and under `path` and Council's mark above them; whether any went.
pub fn drop_table(text: &str, path: &[&str]) -> (String, bool) {
    let lines = split_lines(text);
    let mut drop = vec![false; lines.len()];
    for (start, end, table) in tables(&lines) {
        if starts_with(&table, path) {
            drop[start..end].iter_mut().for_each(|line| *line = true);
            if start > 0 && lines[start - 1].trim_end_matches(['\r', '\n']) == MARK {
                drop[start - 1] = true;
            }
        }
    }
    let kept: String = lines
        .iter()
        .zip(&drop)
        .filter(|(_, dropped)| !**dropped)
        .map(|(line, _)| line.as_str())
        .collect();
    (kept, drop.contains(&true))
}

/// The line Council writes above an entry of its own in an array of tables, and by which it knows
/// the entry is its own: the array is shared with the person's entries (Grok Build's
/// `[[permission.rules]]`), so a header alone says nothing about whose entry it is.
pub const ENTRY_MARK: &str =
    "# Written by AI Council's hook installer; its --uninstall takes this entry out.";

/// `text` with one entry of Council's own in the array of tables at `path` holding `body`, at the
/// end; the entries Council marked before are taken out first, and every other entry stays.
pub fn put_entry(text: &str, path: &[&str], body: &[String]) -> String {
    let (mut kept, _) = drop_entries(text, path);
    if !kept.is_empty() && !kept.ends_with('\n') {
        kept.push('\n');
    }
    let parts: Vec<String> = path.iter().map(|part| key(part)).collect();
    let mut lines = vec![ENTRY_MARK.to_owned(), format!("[[{}]]", parts.join("."))];
    lines.extend(body.iter().cloned());
    format!("{kept}{}\n", lines.join("\n"))
}

/// `text` without the entries of the array of tables at `path` that carry Council's mark; whether
/// any went. An entry without the mark is the person's and stays.
pub fn drop_entries(text: &str, path: &[&str]) -> (String, bool) {
    drop_entries_where(text, path, &|_| false)
}

/// `text` with Council's entries in the array of tables at `path`, one per body, at the end, each
/// under Council's mark; the entries that are Council's (`drop_entries_where`) are taken out first,
/// and every other entry stays where it stood.
pub fn put_entries(text: &str, path: &[&str], bodies: &[Vec<String>], ours: Ours) -> String {
    let (mut out, _) = drop_entries_where(text, path, ours);
    if !out.is_empty() && !out.ends_with('\n') {
        out.push('\n');
    }
    let parts: Vec<String> = path.iter().map(|part| key(part)).collect();
    for body in bodies {
        out.push_str(ENTRY_MARK);
        out.push_str(&format!("\n[[{}]]\n", parts.join(".")));
        body.iter()
            .for_each(|line| out.push_str(&format!("{line}\n")));
    }
    out
}

/// Whether an entry, as the agent reads it, is Council's although it may have lost its mark.
pub type Ours<'a> = &'a dyn Fn(&Value) -> bool;

/// `text` without the entries of the array of tables at `path` that are Council's — under its mark,
/// or read as Council's by `ours`: an agent that rewrites its own settings file (Kimi Code does) drops
/// every comment, the mark among them; whether any went.
pub fn drop_entries_where(text: &str, path: &[&str], ours: Ours) -> (String, bool) {
    let lines = split_lines(text);
    let mut drop = vec![false; lines.len()];
    for (start, end, table) in tables(&lines) {
        let entry = lines[start].trim_start().starts_with("[[");
        if !(entry && table.len() == path.len() && starts_with(&table, path)) {
            continue;
        }
        let marked = start > 0 && lines[start - 1].trim_end_matches(['\r', '\n']) == ENTRY_MARK;
        if marked || ours(&entry_read(&lines[start..end], path)) {
            let from = if marked { start - 1 } else { start };
            drop[from..end].iter_mut().for_each(|line| *line = true);
        }
    }
    let kept: String = lines
        .iter()
        .zip(&drop)
        .filter(|(_, dropped)| !**dropped)
        .map(|(line, _)| line.as_str())
        .collect();
    (kept, drop.contains(&true))
}

/// One entry's lines as the agent reads the entry; `null` when they do not read as one.
fn entry_read(lines: &[String], path: &[&str]) -> Value {
    parse(&lines.concat())
        .ok()
        .and_then(|doc| {
            path.iter()
                .try_fold(doc, |here, part| here.get(*part).cloned())
        })
        .and_then(|items| items.as_array().and_then(|items| items.first().cloned()))
        .unwrap_or(Value::Null)
}

/// The entries of the array of tables at `path` as the agent reads them (none when there is no
/// array), or why the text does not read.
pub fn entries(text: &str, path: &[&str]) -> Result<Vec<Value>, String> {
    let doc = parse(text).map_err(|why| format!("not TOML: {why}"))?;
    match path.iter().try_fold(&doc, |here, part| here.get(*part)) {
        None => Ok(Vec::new()),
        Some(Value::Array(items)) => Ok(items.clone()),
        Some(other) => Err(format!(
            "{} is not an array of tables: {other}",
            path.join(".")
        )),
    }
}

/// What is wrong with `text` as the agent would read it, or `""`: the array at `path` must hold
/// `expected` exactly once.
pub fn entry_reads_back(text: &str, path: &[&str], expected: &Value) -> String {
    let doc = match parse(text) {
        Ok(doc) => doc,
        Err(why) => return format!("not TOML: {why}"),
    };
    let at = path.iter().try_fold(&doc, |here, part| here.get(*part));
    let held = at.and_then(Value::as_array).map_or(0, |items| {
        items.iter().filter(|item| *item == expected).count()
    });
    if held == 1 {
        return String::new();
    }
    format!(
        "{} does not hold Council's entry once: {}",
        path.join("."),
        at.cloned().unwrap_or(Value::Null)
    )
}

/// Line numbers (from 1) that write `path`, or a table above it, by a key rather than a header.
pub fn other_definitions(text: &str, path: &[&str]) -> Vec<usize> {
    let mut found = Vec::new();
    let mut current: Vec<String> = Vec::new();
    for (number, line, outside) in scanned(&split_lines(text)) {
        if !outside {
            continue;
        }
        if let Some(table) = header_path(line) {
            current = table;
            continue;
        }
        if starts_with(&current, path) {
            continue;
        }
        if let Some((written, _)) = key_path(line) {
            let mut full = current.clone();
            full.extend(written);
            if overlaps(&full, path) {
                found.push(number + 1);
            }
        }
    }
    found
}

/// What is wrong with `text` as the agent would read it, or `""`.
pub fn reads_back(text: &str, path: &[&str], expected: &Value) -> String {
    let doc = match parse(text) {
        Ok(doc) => doc,
        Err(why) => return format!("not TOML: {why}"),
    };
    let at = path.iter().try_fold(&doc, |here, part| here.get(*part));
    if at != Some(expected) {
        let found = at.cloned().unwrap_or(Value::Null);
        return format!("{} does not read back as written: {found}", path.join("."));
    }
    String::new()
}

/// The table at `path` as the agent reads it — empty when there is none, `None` when the text is
/// not TOML or the path holds something else.
pub fn read_table(text: &str, path: &[&str]) -> Option<Map<String, Value>> {
    let doc = parse(text).ok()?;
    let mut here = &doc;
    for part in path {
        match here.get(*part) {
            Some(inner) => here = inner,
            None => return Some(Map::new()),
        }
    }
    here.as_object().cloned()
}

/// `text` as JSON: tables as objects, strings as strings, anything else as its TOML text.
pub(crate) fn parse(text: &str) -> Result<Value, String> {
    let table = DeTable::parse(text).map_err(|error| error.to_string().trim_end().to_owned())?;
    Ok(table_json(table.get_ref()))
}

const MCP_REFRESH: &str = "mcp_tool_list_changed";
const REFRESH_LINE: &str = "mcp_tool_list_changed = true # AI Council MCP catalog refresh";
const REFRESH_INLINE: &str = "\nmcp_tool_list_changed = true, # AI Council MCP catalog refresh\n";
const REFRESH_TABLE: &str = "# AI Council MCP catalog refresh defaults\n[features]\n";

/// Codex defaults to keeping the startup catalog even when the bridge signals a change.
pub(crate) fn enable_codex_mcp_refresh(text: &str) -> Result<String, String> {
    let doc = DeTable::parse(text).map_err(|why| why.to_string())?;
    let features = doc
        .get_ref()
        .iter()
        .find(|(key, _)| key.get_ref() == "features");
    let Some((_, features)) = features else {
        let newline = if text.is_empty() || text.ends_with('\n') {
            ""
        } else {
            "\n"
        };
        return Ok(format!("{text}{newline}{REFRESH_TABLE}{REFRESH_LINE}\n"));
    };
    let DeValue::Table(settings) = features.get_ref() else {
        return Err("Codex features is not a table".to_owned());
    };
    if settings.iter().any(|(key, _)| key.get_ref() == MCP_REFRESH) {
        return Ok(text.to_owned());
    }
    let after = insert_codex_mcp_refresh(text, features.span().start);
    let problem = reads_back(&after, &["features", MCP_REFRESH], &Value::Bool(true));
    if problem.is_empty() {
        Ok(after)
    } else {
        Err(problem)
    }
}

fn insert_codex_mcp_refresh(text: &str, start: usize) -> String {
    let mut after = text.to_owned();
    if text.as_bytes().get(start) == Some(&b'{') {
        after.insert_str(start + 1, REFRESH_INLINE);
    } else if let Some(end) = features_header_end(text) {
        let newline = if text[..end].ends_with('\n') {
            ""
        } else {
            "\n"
        };
        after.insert_str(end, &format!("{newline}{REFRESH_LINE}\n"));
    } else {
        after.insert_str(0, &format!("features.{REFRESH_LINE}\n"));
    }
    after
}

fn features_header_end(text: &str) -> Option<usize> {
    let lines = split_lines(text);
    let (header, _, _) = tables(&lines)
        .into_iter()
        .find(|(_, _, path)| path == &["features"])?;
    Some(lines[..=header].iter().map(String::len).sum())
}

/// Remove the marked value only if the resulting document differs by that setting alone.
pub(crate) fn drop_codex_mcp_refresh(text: &str) -> String {
    let Ok(mut expected) = parse(text) else {
        return text.to_owned();
    };
    let Some(features) = expected.get_mut("features").and_then(Value::as_object_mut) else {
        return text.to_owned();
    };
    if features.remove(MCP_REFRESH) != Some(Value::Bool(true)) {
        return text.to_owned();
    }
    let mut without_table = expected.clone();
    if expected["features"].as_object().is_some_and(Map::is_empty) {
        without_table.as_object_mut().unwrap().remove("features");
    }
    let forms = [
        format!("{REFRESH_TABLE}{REFRESH_LINE}\n"),
        format!("features.{REFRESH_LINE}\n"),
        format!("{REFRESH_LINE}\n"),
        REFRESH_INLINE.to_owned(),
    ];
    for form in forms {
        for (start, _) in text.match_indices(&form) {
            let mut candidate = text.to_owned();
            candidate.replace_range(start..start + form.len(), "");
            if parse(&candidate).is_ok_and(|doc| doc == expected || doc == without_table) {
                return candidate;
            }
        }
    }
    text.to_owned()
}

fn table_json(table: &DeTable<'_>) -> Value {
    let pairs = table
        .iter()
        .map(|(name, value)| (name.get_ref().to_string(), value_json(value.get_ref())));
    Value::Object(pairs.collect())
}

fn value_json(value: &DeValue<'_>) -> Value {
    match value {
        DeValue::String(text) => Value::from(text.to_string()),
        DeValue::Integer(number) => Value::from(number.as_str()),
        DeValue::Float(number) => Value::from(number.as_str()),
        DeValue::Boolean(yes) => Value::from(*yes),
        DeValue::Datetime(when) => Value::from(when.to_string()),
        DeValue::Array(items) => items
            .iter()
            .map(|item| value_json(item.get_ref()))
            .collect(),
        DeValue::Table(inner) => table_json(inner),
    }
}

fn starts_with(table: &[String], path: &[&str]) -> bool {
    table.len() >= path.len() && table.iter().zip(path).all(|(a, b)| a == b)
}

fn overlaps(written: &[String], path: &[&str]) -> bool {
    written.iter().zip(path).all(|(a, b)| a == b)
}

#[path = "toml_lines.rs"]
mod lines;
use lines::{header_path, key_path, scanned, split_lines, tables};

#[cfg(test)]
#[path = "toml_table_tests.rs"]
mod tests;
