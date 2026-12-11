//! Council's plugin for Claude Desktop: the only documented way a hook reaches a Cowork session.
//! Chat ignores hooks altogether and the Code tab is Claude Code on this machine (the `claude-code`
//! target); Cowork loads `hooks/hooks.json` of a plugin, and a plugin reaches chat and Cowork only
//! from the claude.ai account — never from this machine's settings.
//!
//! So Council puts the plugin where it can and leaves the upload to the person: in the directory
//! `levels.hooks.place` of this agent, `.claude-plugin/plugin.json` and `hooks/hooks.json` in Claude
//! Code's form (checked on a plugin loaded by `claude --plugin-dir`, 2.1.341), and the same two
//! files as `ai-council-plugin.zip` beside them for Customize → Plugins → Add → Upload plugin
//! (`install.hooks.act` says so).
//!
//! Every command names the agent (`<program> --agent claude-desktop <hook>`) and is wrapped in a
//! check for the program: a Cowork session runs in the cloud by default, where Council was never
//! installed, and a hook there must do nothing and say nothing — otherwise the person meets
//! `command not found` from a hook nobody could check (owner's requirement, HK-D26). `exec` hands
//! the program's own exit code back, so a refusal and a held turn still work where the program is.
//!
//! What it does not do: upload the plugin (only the person can), or take out of the account a plugin
//! uploaded from an older zip — the upload is the account's, not this machine's. The plugin carries
//! no version: its commands call the program at its one place, so the plugin ages with it.

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};

use crate::env::Env;
use crate::install::files::{pretty, write_keeping_mode, write_replacing};
use crate::install::zip;

/// The plugin's files, relative to its directory: the manifest, the hooks, and the archive uploaded
/// into the account.
const MANIFEST: &str = ".claude-plugin/plugin.json";
const HOOKS: &str = "hooks/hooks.json";
const ARCHIVE: &str = "ai-council.zip";

pub struct ClaudePlugin {
    dir: PathBuf,
    agent: String,
    /// The plugin's name and description, as the manifest the person uploads carries them.
    name: String,
    description: String,
    /// The rows of `install.hooks`: `{event, matcher, hook, timeout, async?}`, one per hook.
    rows: Vec<Value>,
    /// What the person must do themselves: upload the archive once (`install.hooks.act`).
    act: String,
    note: String,
}

impl ClaudePlugin {
    /// The plugin the registry gives `record`, in the directory `place`.
    pub fn of(record: &Value, place: &Path) -> Self {
        let entry = &record["install"]["hooks"];
        let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
        Self {
            dir: place.to_path_buf(),
            agent: text(&record["id"]),
            name: text(&entry["plugin"]["name"]),
            description: text(&entry["plugin"]["description"]),
            rows: entry["rows"].as_array().cloned().unwrap_or_default(),
            act: text(&entry["act"]),
            note: text(&entry["note"]),
        }
    }

    pub fn act(&self) -> &str {
        &self.act
    }

    pub fn describe(&self) -> Vec<String> {
        let what = if self.note.is_empty() {
            "Council's plugin, put in by the installer; the person uploads the zip once"
        } else {
            &self.note
        };
        vec![format!("      hooks     {} ({what})", self.dir.display())]
    }

    /// The plugin in place — the two files and the archive of them; nothing is written when they are
    /// there as they would be written, the archive included.
    pub fn put(&self, env: &Env) -> Result<String, String> {
        let program = crate::install::claude_code::program(env);
        let program = program.display().to_string();
        let plugin = [(MANIFEST, self.manifest()), (HOOKS, self.hooks(&program))];
        let archive = self.archive(&plugin);
        let stale = self.stale(&plugin);
        let archive_stale = fs::read(self.dir.join(ARCHIVE)).ok().as_deref() != Some(&archive[..]);
        if stale.is_empty() && !archive_stale {
            return Ok(format!(
                "{}: Council's plugin already in place",
                self.dir.display()
            ));
        }
        fs::create_dir_all(&self.dir)
            .map_err(|error| format!("could not create {}: {error}", self.dir.display()))?;
        for (path, text) in stale {
            write_keeping_mode(&self.dir.join(path), text, false)?;
        }
        if archive_stale {
            write_replacing(&self.dir.join(ARCHIVE), &archive)?;
        }
        Ok(super::said_with(
            format!(
                "{}: Council's plugin put in (hooks on {})",
                self.dir.display(),
                self.events().join(", ")
            ),
            [&self.note, &self.act],
        ))
    }

    /// The files that are not on disk as they would be written, each with its text.
    fn stale<'a>(&self, plugin: &'a [(&'a str, String)]) -> Vec<(&'a str, &'a str)> {
        plugin
            .iter()
            .filter(|(path, text)| self.read(path).as_deref() != Some(text.as_str()))
            .map(|(path, text)| (*path, text.as_str()))
            .collect()
    }

    /// The files the plugin is made of: what the uninstall takes out, and what it watches for empty
    /// directories.
    pub fn files(&self) -> Vec<PathBuf> {
        [MANIFEST, HOOKS, ARCHIVE]
            .iter()
            .map(|name| self.dir.join(name))
            .collect()
    }

    pub fn drop(&self) -> Result<String, String> {
        let present: Vec<PathBuf> = self.files().into_iter().filter(|f| f.is_file()).collect();
        if present.is_empty() {
            return Ok(format!("{}: no Council plugin", self.dir.display()));
        }
        for path in &present {
            fs::remove_file(path)
                .map_err(|error| format!("could not remove {}: {error}", path.display()))?;
        }
        for dir in [
            self.dir.join("hooks"),
            self.dir.join(".claude-plugin"),
            self.dir.clone(),
        ] {
            let empty = fs::read_dir(&dir).is_ok_and(|mut entries| entries.next().is_none());
            if empty {
                fs::remove_dir(&dir)
                    .map_err(|error| format!("could not remove {}: {error}", dir.display()))?;
            }
        }
        Ok(format!(
            "{}: Council's plugin taken out",
            self.dir.display()
        ))
    }

    /// The plugin's manifest: its name, what it does, whose it is, and the licence of the tree it is
    /// made from (no version — the commands call the program at its one place, so the plugin ages
    /// with it).
    fn manifest(&self) -> String {
        let manifest = json!({
            "name": self.name,
            "description": self.description,
            "author": {"name": "The AI Council Authors"},
            "license": "Apache-2.0",
        });
        String::from_utf8(pretty(&manifest)).unwrap_or_default()
    }

    /// `hooks/hooks.json`: Claude Code's form, `{<event>: [{"matcher"?, "hooks": [{"type": "command",
    /// "command", "timeout", "async"?}]}]}`, one group per row — the rows and their order are the
    /// registry's.
    fn hooks(&self, program: &str) -> String {
        let mut events: Map<String, Value> = Map::new();
        for row in &self.rows {
            let hook = row["hook"].as_str().unwrap_or_default();
            let group = group_of(row, &self.command(program, hook));
            let at = row["event"].as_str().unwrap_or_default();
            let list = events.entry(at.to_owned()).or_insert_with(|| json!([]));
            match list.as_array_mut() {
                Some(list) => list.push(group),
                None => *list = json!([group]),
            }
        }
        let document = json!({ "hooks": Value::Object(events) });
        String::from_utf8(pretty(&document)).unwrap_or_default()
    }

    /// What one hook runs: the program, named to it, or nothing at all where there is no program.
    fn command(&self, program: &str, hook: &str) -> String {
        format!(
            "sh -c 'p=\"{program}\"; [ -x \"$p\" ] || exit 0; exec \"$p\" --agent {} {hook}'",
            self.agent
        )
    }

    /// The archive the person uploads: the same two texts, byte for byte.
    fn archive(&self, plugin: &[(&str, String)]) -> Vec<u8> {
        let files: Vec<(&str, &[u8])> = plugin
            .iter()
            .map(|(path, text)| (*path, text.as_bytes()))
            .collect();
        zip::stored(&files)
    }

    fn read(&self, path: &str) -> Option<String> {
        fs::read_to_string(self.dir.join(path)).ok()
    }

    /// The events the plugin's hooks are on, each once, in the rows' order.
    fn events(&self) -> Vec<String> {
        let mut names: Vec<String> = Vec::new();
        for row in &self.rows {
            let event = row["event"].as_str().unwrap_or_default().to_owned();
            if !names.contains(&event) {
                names.push(event);
            }
        }
        names
    }
}

/// One row as a group of Claude Code's form: the matcher where the row has one, the command and its
/// time limit in seconds, and `async` where the row is one.
fn group_of(row: &Value, command: &str) -> Value {
    let mut handler = Map::new();
    handler.insert("type".to_owned(), json!("command"));
    handler.insert("command".to_owned(), json!(command));
    handler.insert("timeout".to_owned(), row["timeout"].clone());
    if row["async"].as_bool() == Some(true) {
        handler.insert("async".to_owned(), json!(true));
    }
    let mut group = Map::new();
    if let Some(matcher) = row["matcher"].as_str() {
        group.insert("matcher".to_owned(), json!(matcher));
    }
    group.insert("hooks".to_owned(), json!([Value::Object(handler)]));
    Value::Object(group)
}
