//! Council's hooks in an agent's YAML settings — Hermes's `hooks:` block —, as the registry gives
//! them (`install.hooks`): under `<key>.<event>`, one list item per hook, `command` running the hook
//! program with the agent named and `timeout` written out. An item whose command runs the program in
//! this hooks root is Council's and is replaced; the person's own items on the same event stay as they
//! stand (`yaml_block::put_child_item`).
//!
//! What it does not do: approve a hook. An agent that runs a new hook only once a person approves it
//! (Hermes) is told about in `act`; writing the approval would loosen the agent's own protection.

use std::path::PathBuf;

use serde_json::Value;

use super::command_word::{no_word, program_word, shells_here, windows_shells, Shell};
use super::server::read;
use crate::env::Env;
use crate::install::files::{write_keeping_mode, write_or_take_out};
use crate::install::yaml_block;
use crate::places::Places;

struct Row {
    event: String,
    hook: String,
    timeout: u64,
}

pub struct YamlHooks {
    config: PathBuf,
    agent: String,
    key: String,
    rows: Vec<Row>,
    note: String,
    /// What the person must do themselves for the hooks to run (`install.hooks.act`).
    act: String,
    windows_shells: Vec<Shell>,
}

impl YamlHooks {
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
                    hook: text(&row["hook"]),
                    timeout: row["timeout"].as_u64().unwrap_or_default(),
                })
                .collect(),
            note: text(&entry["note"]),
            act: text(&entry["act"]),
            windows_shells: windows_shells(entry),
        }
    }

    pub fn act(&self) -> &str {
        &self.act
    }

    pub fn describe(&self) -> Vec<String> {
        let mut lines: Vec<String> = self
            .rows
            .iter()
            .map(|row| {
                format!(
                    "      hooks     {} ({}.{}: {})",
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
        let program = crate::install::claude_code::program(env);
        let config = self.config.display();
        if !program.is_file() {
            return Err(format!(
                "the hook program is not at {}, so no hook was registered in {config}",
                program.display()
            ));
        }
        let shells = shells_here(&self.windows_shells);
        let shown = program.display().to_string();
        let word = program_word(&shown, &shells)
            .ok_or_else(|| no_word(&self.agent, &shown, &shells, &self.config))?;
        let ours = marker(env);
        let mut text = read(&self.config)?;
        let before = text.clone();
        for event in self.events() {
            let item = self.items(&word, event);
            text = yaml_block::put_child_item(&text, &self.key, event, &item, |lines| {
                is_ours(lines, &ours)
            })
            .map_err(|why| format!("{config} was not changed: {why}"))?;
        }
        let said = if text == before {
            format!("{config}: {} already in place.", self.named())
        } else {
            write_keeping_mode(&self.config, &text, true)?;
            format!("{config}: {} registered.", self.named())
        };
        Ok(super::said_with(said, [&self.note, &self.act]))
    }

    /// The settings file the hooks are in.
    pub fn file(&self) -> PathBuf {
        self.config.clone()
    }

    pub fn drop(&self, env: &Env) -> Result<String, String> {
        let config = self.config.display();
        let ours = marker(env);
        let mut text = read(&self.config)?;
        let before = text.clone();
        for event in self.events() {
            text =
                yaml_block::drop_child_item(&text, &self.key, event, |lines| is_ours(lines, &ours))
                    .map_err(|why| format!("{config} was not changed: {why}"))?;
        }
        if text == before {
            return Ok(format!("{config}: no Council hook"));
        }
        let gone = write_or_take_out(&self.config, &text, true)?;
        let file = if gone {
            ", and the file, which held nothing else"
        } else {
            ""
        };
        Ok(format!("{config}: Council's hook taken out{file}"))
    }

    /// The events the rows name, each once, in the rows' order.
    fn events(&self) -> Vec<&str> {
        let mut events: Vec<&str> = Vec::new();
        for row in &self.rows {
            if !events.contains(&row.event.as_str()) {
                events.push(&row.event);
            }
        }
        events
    }

    /// Council's items on `event`: `- command: "<program> --agent <id> <hook>"` and its timeout.
    fn items(&self, program: &str, event: &str) -> Vec<String> {
        let mut lines = Vec::new();
        for row in self.rows.iter().filter(|row| row.event == event) {
            let command = format!("{program} --agent {} {}", self.agent, row.hook);
            lines.push(format!("- command: {}", Value::from(command)));
            lines.push(format!("  timeout: {}", row.timeout));
        }
        lines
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

/// The program in this hooks root, as a command line names it (`.exe` or not).
fn marker(env: &Env) -> String {
    let root = Places::resolve(env).hooks_root;
    root.join("ai-council-bin")
        .join("council-hooks")
        .display()
        .to_string()
}

/// Whether an item's lines run the program in this hooks root, whichever separators its path was
/// written with. A line holds the command as a double-quoted scalar, so a backslash in it is doubled.
fn is_ours(lines: &[String], marker: &str) -> bool {
    let slashed = |text: &str| text.replace("\\\\", "\\").replace('\\', "/");
    let marker = slashed(marker);
    lines.iter().any(|line| slashed(line).contains(&marker))
}

#[cfg(test)]
mod tests {
    use super::is_ours;

    #[test]
    fn a_windows_item_is_known_as_council_s_whatever_its_separators() {
        let marker = r"C:\Users\anna\.claude\hooks\ai-council-bin\council-hooks";
        let lines = |command: &str| {
            vec![
                format!("- command: {}", serde_json::Value::from(command)),
                "  timeout: 5".to_owned(),
            ]
        };
        for command in [
            r"C:\Users\anna\.claude\hooks\ai-council-bin\council-hooks.exe --agent hermes x",
            "C:/Users/anna/.claude/hooks/ai-council-bin/council-hooks.exe --agent hermes x",
            r#""C:\Users\anna\.claude\hooks\ai-council-bin\council-hooks.exe" --agent hermes x"#,
        ] {
            assert!(is_ours(&lines(command), marker), "{command}");
        }
        assert!(!is_ours(&lines(r"C:\Users\anna\bin\other.exe"), marker));
    }
}
