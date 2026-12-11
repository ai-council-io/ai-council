//! Council's hooks in an agent's TOML settings — Kimi Code's `[[hooks]]` in `config.toml` —, as the
//! registry gives them (`install.hooks`): one entry of the array of tables `key` per row, holding the
//! event, the matcher where the row has one, the command running the hook program with the agent
//! named, and the timeout — nothing else, since Kimi refuses a whole `config.toml` whose hook carries
//! another field. Every entry goes in at the end under Council's mark; the person's entries and every
//! other byte of the file stay (`toml_table::put_entries`).
//!
//! An entry is Council's when it carries the mark, or when its command runs a program of this hooks
//! root: Kimi writes `config.toml` itself and drops comments, and an entry known by its mark alone
//! would then be written a second time by the next install.
//!
//! What it does not do: write a file that does not read back. Before writing, the result is read by a
//! real TOML reader and the array must hold the person's entries as they were, then Council's, each
//! once; anything else is refused and the file is left as it stood.

use std::path::PathBuf;

use serde_json::{json, Value};

use super::command_word::{
    first_word, names_program, no_word, program_word, shells_here, windows_shells, Shell,
};
use super::server::read;
use crate::env::Env;
use crate::install::files::write_keeping_mode;
use crate::install::toml_table::{self, basic_string, Ours};
use crate::places::Places;

struct Row {
    event: String,
    matcher: Option<String>,
    hook: String,
    timeout: u64,
}

pub struct TomlHooks {
    config: PathBuf,
    agent: String,
    key: String,
    rows: Vec<Row>,
    note: String,
    windows_shells: Vec<Shell>,
}

impl TomlHooks {
    /// The hooks the registry gives `record`, in `config`.
    pub fn of(record: &Value, config: PathBuf) -> Self {
        let entry = &record["install"]["hooks"];
        let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
        let rows = entry["rows"]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_default();
        Self {
            config,
            agent: text(&record["id"]),
            key: text(&entry["key"]),
            rows: rows
                .iter()
                .map(|row| Row {
                    event: text(&row["event"]),
                    matcher: row["matcher"].as_str().map(str::to_owned),
                    hook: text(&row["hook"]),
                    timeout: row["timeout"].as_u64().unwrap_or_default(),
                })
                .collect(),
            note: text(&entry["note"]),
            windows_shells: windows_shells(entry),
        }
    }

    pub fn describe(&self) -> Vec<String> {
        let mut lines: Vec<String> = self
            .rows
            .iter()
            .map(|row| {
                format!(
                    "      hooks     {} ([[{}]] {}: {})",
                    self.config.display(),
                    self.key,
                    row.event,
                    row.hook
                )
            })
            .collect();
        lines.extend((!self.note.is_empty()).then(|| format!("      {}", self.note)));
        lines
    }

    pub fn put(&self, env: &Env) -> Result<String, String> {
        let word = self.program_word(env)?;
        let config = self.config.display();
        let text = read(&self.config)?;
        let new = self.with_ours(&text, &word, &marker(env))?;
        let said = if new == text {
            format!("{config}: {} already in place.", self.named())
        } else {
            write_keeping_mode(&self.config, &new, true)?;
            format!("{config}: {} registered.", self.named())
        };
        Ok(super::said_with(said, [&self.note, ""]))
    }

    /// The settings file the hooks are in.
    pub fn file(&self) -> PathBuf {
        self.config.clone()
    }

    pub fn drop(&self, env: &Env) -> Result<String, String> {
        let config = self.config.display();
        let text = read(&self.config)?;
        let marker = marker(env);
        let (new, taken, _) = self.without_ours(&text, &|entry| is_ours(entry, &marker))?;
        if !taken {
            return Ok(format!("{config}: no Council hook"));
        }
        if new.trim().is_empty() {
            std::fs::remove_file(&self.config).map_err(|why| format!("{config}: {why}"))?;
            return Ok(format!(
                "{config}: Council's hooks taken out, and the file, which held nothing else"
            ));
        }
        write_keeping_mode(&self.config, &new, true)?;
        Ok(format!("{config}: Council's hooks taken out"))
    }

    /// How a hook command names the program, refused where the program is missing or no form of its
    /// path reads in every shell the agent may hand the command to.
    fn program_word(&self, env: &Env) -> Result<String, String> {
        let program = crate::install::claude_code::program(env);
        if !program.is_file() {
            return Err(format!(
                "the hook program is not at {}, so no hook was registered in {}",
                program.display(),
                self.config.display()
            ));
        }
        let shells = shells_here(&self.windows_shells);
        let shown = program.display().to_string();
        program_word(&shown, &shells)
            .ok_or_else(|| no_word(&self.agent, &shown, &shells, &self.config))
    }

    /// `text` with Council's entries in, read back first: the person's entries as they were, then
    /// Council's, each once.
    fn with_ours(&self, text: &str, word: &str, marker: &str) -> Result<String, String> {
        let ours = |entry: &Value| is_ours(entry, marker);
        let (_, _, mut expected) = self.without_ours(text, &ours)?;
        let mut bodies = Vec::new();
        for row in &self.rows {
            let command = self.command(word, row);
            bodies.push(body(row, &command));
            expected.push(read_as(row, &command));
        }
        let path = [self.key.as_str()];
        let new = toml_table::put_entries(text, &path, &bodies, &ours);
        if toml_table::entries(&new, &path).ok() != Some(expected) {
            return Err(format!(
                "{} was not changed: Council's hooks did not read back as written",
                self.config.display()
            ));
        }
        Ok(new)
    }

    /// `text` without Council's entries, whether any went, and the person's entries that stay, as the
    /// agent reads them — refused when the file does not read as TOML before or after, or when an
    /// entry Council knows by its command is still there (written some way the lines do not show).
    fn without_ours(&self, text: &str, ours: Ours) -> Result<(String, bool, Vec<Value>), String> {
        let config = self.config.display();
        let path = [self.key.as_str()];
        let refused = |why: String| format!("{config} was not changed: {why}");
        toml_table::entries(text, &path).map_err(refused)?;
        let (kept, taken) = toml_table::drop_entries_where(text, &path, ours);
        let left = toml_table::entries(&kept, &path).map_err(refused)?;
        if left.iter().any(ours) {
            return Err(refused(format!(
                "a hook of Council's in {} is not written as an entry of its own",
                self.key
            )));
        }
        Ok((kept, taken, left))
    }

    fn command(&self, program: &str, row: &Row) -> String {
        format!("{program} --agent {} {}", self.agent, row.hook)
    }

    /// "the update-notice hook", or "the a, b hooks".
    fn named(&self) -> String {
        let hooks: Vec<&str> = self.rows.iter().map(|row| row.hook.as_str()).collect();
        match hooks.as_slice() {
            [one] => format!("the {one} hook"),
            many => format!("the {} hooks", many.join(", ")),
        }
    }
}

/// An entry's lines: the event, the matcher where there is one, the command and the timeout.
fn body(row: &Row, command: &str) -> Vec<String> {
    let mut lines = vec![format!("event = {}", basic_string(&row.event))];
    lines.extend(
        row.matcher
            .as_deref()
            .map(|matcher| format!("matcher = {}", basic_string(matcher))),
    );
    lines.push(format!("command = {}", basic_string(command)));
    lines.push(format!("timeout = {}", row.timeout));
    lines
}

/// An entry as the TOML reader hands it back (`toml_table::parse`: a number as its text).
fn read_as(row: &Row, command: &str) -> Value {
    let mut entry = json!({"event": row.event});
    if let Some(matcher) = &row.matcher {
        entry["matcher"] = Value::from(matcher.as_str());
    }
    entry["command"] = Value::from(command);
    entry["timeout"] = Value::from(row.timeout.to_string());
    entry
}

/// Whether an entry's command runs a program of this hooks root.
fn is_ours(entry: &Value, marker: &str) -> bool {
    entry["command"]
        .as_str()
        .and_then(first_word)
        .is_some_and(|word| names_program(&word, marker))
}

/// The start of the path of every program in this hooks root's tree: `<root>/ai-council-`.
fn marker(env: &Env) -> String {
    Places::resolve(env)
        .hooks_root
        .join("ai-council-")
        .display()
        .to_string()
}
