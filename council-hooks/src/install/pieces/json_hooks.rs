//! Council's hooks in an agent's JSON file, as the registry gives them (`install.hooks.rows`), in the
//! agent's layout (`install.hooks.layout`, `json_hook_layouts.rs`): Codex's `hooks.json` and the
//! `settings.json` of Qwen Code and Gemini CLI in Claude Code's form, under `hooks`, beside the
//! person's own; Cursor's `hooks.json` of `version` 1; Antigravity's `hooks.json`, where Council's
//! hooks are the entry `install.hooks.entry`; Grok Build's `hooks/ai-council.json`, a file of
//! Council's own in the directory the agent reads hooks from (`install.hooks.file`), taken out whole
//! when nothing else is in it; Factory Droid's `hooks.json`, whose events stand at the top of the
//! file (`top`), taken out whole when Council's hooks were all it held; or Kiro's
//! `hooks/ai-council.json`, a v1 hook document whose `hooks` is one list (`list`).
//!
//! The command runs the hook program with the agent named (`<program> --agent <id> <hook>`, the
//! program's path in a form every shell the agent may use reads — `command_word.rs`), followed by
//! `install.hooks.guard` where the agent needs one (Gemini CLI's ` || exit 1`: a missing program
//! exits 127, which Gemini takes as a refusal of the whole turn; left off where PowerShell reads the
//! command). Timeouts are written as the rows give them, in the agent's own unit.
//!
//! The file: plain JSON is rewritten whole; a file with comments or trailing commas gets its hooks
//! member set or taken out and nothing else (`jsonc`), refused unless it reads back as Council wrote
//! it. A `hooks` member Council's leaving emptied goes with it.
//!
//! What it does not do: make the agent trust a hook. An agent that runs a new or changed hook only
//! once a person trusts it (Codex's `/hooks`) is told about in `act`; writing the trust would loosen
//! the agent's own protection.

use std::fs;
use std::path::PathBuf;

use serde_json::{Map, Value};

use super::command_word::{no_word, program_word, shells_here, takes_guard, windows_shells, Shell};
use super::json_hook_layouts::{self as layouts, Edit, Layout, Row};
use super::server::read;
use crate::env::Env;
use crate::install::files::{pretty, write_or_take_out};
use crate::install::jsonc;
use crate::places::Places;

pub struct JsonHooks {
    file: PathBuf,
    own_file: bool,
    agent: String,
    rows: Vec<Row>,
    note: String,
    /// What the person must do themselves for the hooks to run (`install.hooks.act`).
    act: String,
    guard: String,
    layout: Layout,
    /// The member of the file the hooks are under: `hooks`, or Council's entry.
    member: String,
    /// The `version` a `handlers` file carries; a file of another one is refused.
    version: Value,
    /// The shells the agent hands the command to on Windows (`install.hooks.windows_shells`).
    windows_shells: Vec<Shell>,
}

impl JsonHooks {
    /// The hooks the registry gives `record`, in the file at `place` — or, when the registry names
    /// a file of Council's own, in that file in the directory `place`.
    pub fn of(record: &Value, place: PathBuf) -> Self {
        let entry = &record["install"]["hooks"];
        let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
        let own = entry["file"].as_str();
        let layout = Layout::of(&entry["layout"]);
        let rows = entry["rows"]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_default();
        Self {
            file: own.map_or_else(|| place.clone(), |name| place.join(name)),
            own_file: own.is_some(),
            agent: text(&record["id"]),
            rows: rows.iter().map(row_of).collect(),
            note: text(&entry["note"]),
            act: text(&entry["act"]),
            guard: text(&entry["guard"]),
            member: match layout {
                Layout::Entry => text(&entry["entry"]),
                _ => "hooks".to_owned(),
            },
            layout,
            version: entry["version"].clone(),
            windows_shells: windows_shells(entry),
        }
    }

    pub fn act(&self) -> &str {
        &self.act
    }

    pub fn describe(&self) -> Vec<String> {
        let mut lines = vec![format!(
            "      hooks     {} ({})",
            self.file.display(),
            self.named()
        )];
        lines.extend((!self.note.is_empty()).then(|| format!("      {}", self.note)));
        lines
    }

    pub fn put(&self, env: &Env) -> Result<String, String> {
        let program = crate::install::claude_code::program(env);
        let file = self.file.display().to_string();
        if !program.is_file() {
            return Err(format!(
                "the hook program is not at {}, so no hook was registered in {file}",
                program.display()
            ));
        }
        let (doc, before) = self.with_ours(env, &program.display().to_string())?;
        let said = if serde_json::to_string(&doc).unwrap_or_default() == before {
            format!(
                "{file}: Council's hooks ({}) already in place",
                self.named()
            )
        } else {
            self.store(&doc)?;
            format!("{file}: Council's hooks ({}) registered", self.named())
        };
        Ok(super::said_with(said, [&self.note, &self.act]))
    }

    /// The file's object with Council's rows in, running `program`, and the object as it was read.
    fn with_ours(&self, env: &Env, program: &str) -> Result<(Map<String, Value>, String), String> {
        let (mut doc, blank) = self.read()?;
        let before = serde_json::to_string(&doc).unwrap_or_default();
        self.check_version(&mut doc, blank)?;
        let (word, guard) = self.command_parts(program)?;
        let command = |hook: &str| format!("{word} --agent {} {hook}{guard}", self.agent);
        let (marker, file) = (marker(env), self.file.display().to_string());
        if self.layout == Layout::List {
            let mut items = self.listed(&doc)?;
            layouts::put_listed(&marker, &mut items, &self.rows, &command);
            doc.insert(self.member.clone(), Value::Array(items));
            return Ok((doc, before));
        }
        let mut table = self.table(&doc)?;
        let edit = Edit {
            layout: self.layout,
            marker: &marker,
            file: &file,
        };
        layouts::put(&edit, &mut table, &self.rows, &command)?;
        if self.layout == Layout::Top {
            doc = table;
        } else {
            doc.insert(self.member.clone(), Value::Object(table));
        }
        Ok((doc, before))
    }

    /// The program's path in a form every shell the agent may use reads, and the guard written after
    /// each command where those shells take one.
    fn command_parts(&self, program: &str) -> Result<(String, &str), String> {
        let shells = shells_here(&self.windows_shells);
        let word = program_word(program, &shells)
            .ok_or_else(|| no_word(&self.agent, program, &shells, &self.file))?;
        let guard = if takes_guard(&shells) {
            self.guard.as_str()
        } else {
            ""
        };
        Ok((word, guard))
    }

    /// The file the hooks are in.
    pub fn file(&self) -> PathBuf {
        self.file.clone()
    }

    pub fn drop(&self, env: &Env) -> Result<String, String> {
        let file = self.file.display().to_string();
        if !self.file.is_file() {
            return Ok(format!("{file}: absent"));
        }
        let (mut doc, _) = self.read()?;
        self.check_version(&mut doc, false)?;
        if !self.take_ours(&mut doc, &marker(env), &file)? {
            return Ok(format!("{file}: no Council hook"));
        }
        let whole_file = self.own_file || !matches!(self.layout, Layout::Groups | Layout::Flat);
        if whole_file && self.emptied(&doc) {
            fs::remove_file(&self.file)
                .map_err(|error| format!("could not take out {file}: {error}"))?;
            return Ok(format!("{file}: taken out"));
        }
        if self.store(&doc)? {
            return Ok(format!(
                "{file}: Council's hooks taken out, and the file, which held nothing else"
            ));
        }
        Ok(if whole_file {
            format!("{file}: Council's hooks taken out, the rest kept")
        } else {
            format!("{file}: Council's hooks taken out")
        })
    }

    /// Nothing but what a file of the layout holds with no hook in it: no member at all, or a
    /// versioned file's `version` and an empty `hooks`.
    fn emptied(&self, doc: &Map<String, Value>) -> bool {
        let versioned = matches!(self.layout, Layout::Handlers | Layout::List);
        let empty = |value: &Value| {
            value.as_object().is_some_and(Map::is_empty)
                || value.as_array().is_some_and(Vec::is_empty)
        };
        doc.iter().all(|(name, value)| {
            versioned && (name == "version" || (name == "hooks" && empty(value)))
        })
    }

    /// Council's hooks out of `doc`; whether there were any.
    fn take_ours(
        &self,
        doc: &mut Map<String, Value>,
        marker: &str,
        file: &str,
    ) -> Result<bool, String> {
        match self.layout {
            Layout::Entry => return Ok(doc.shift_remove(&self.member).is_some()),
            Layout::List => {
                let mut items = self.listed(doc)?;
                let taken = layouts::without_ours_listed(marker, &mut items);
                doc.insert(self.member.clone(), Value::Array(items));
                return Ok(taken);
            }
            _ => {}
        }
        let mut table = self.table(doc)?;
        let edit = Edit {
            layout: self.layout,
            marker,
            file,
        };
        if !layouts::without_ours(&edit, &mut table)? {
            return Ok(false);
        }
        if self.layout == Layout::Top {
            *doc = table;
        } else if table.is_empty() && matches!(self.layout, Layout::Groups | Layout::Flat) {
            doc.shift_remove(&self.member);
        } else {
            doc.insert(self.member.clone(), Value::Object(table));
        }
        Ok(true)
    }

    /// A `handlers` or `list` file is of the registry's `version`: a new one is given it, another is
    /// refused.
    fn check_version(&self, doc: &mut Map<String, Value>, blank: bool) -> Result<(), String> {
        let hooks = match self.layout {
            Layout::Handlers => Value::Object(Map::new()),
            Layout::List => Value::Array(Vec::new()),
            _ => return Ok(()),
        };
        if blank {
            doc.insert("version".to_owned(), self.version.clone());
            doc.insert("hooks".to_owned(), hooks);
        }
        let found = doc.get("version").cloned().unwrap_or(Value::Null);
        if found == self.version {
            return Ok(());
        }
        Err(format!(
            "{} is a hooks file of version {found}, and Council writes version {} only; it was not changed",
            self.file.display(),
            self.version
        ))
    }

    /// The member the hooks are under (`{}` when absent); refused when it is not an object of events.
    fn table(&self, doc: &Map<String, Value>) -> Result<Map<String, Value>, String> {
        if self.layout == Layout::Top {
            return Ok(doc.clone());
        }
        match doc.get(&self.member) {
            None => Ok(Map::new()),
            Some(Value::Object(table)) => Ok(table.clone()),
            Some(_) => Err(format!(
                "{} has \"{}\" that is not an object of events; it was not changed",
                self.file.display(),
                self.member
            )),
        }
    }

    /// A `list` file's hooks (none when absent); refused when they are not a list.
    fn listed(&self, doc: &Map<String, Value>) -> Result<Vec<Value>, String> {
        match doc.get(&self.member) {
            None => Ok(Vec::new()),
            Some(Value::Array(items)) => Ok(items.clone()),
            Some(_) => Err(format!(
                "{} has \"{}\" that is not a list of hooks; it was not changed",
                self.file.display(),
                self.member
            )),
        }
    }

    /// The object in the file, comments and trailing commas allowed, and whether the file was blank.
    fn read(&self) -> Result<(Map<String, Value>, bool), String> {
        let text = read(&self.file)?;
        if text.trim().is_empty() {
            return Ok((Map::new(), true));
        }
        let doc = match serde_json::from_str::<Value>(&text) {
            Ok(Value::Object(doc)) => Some(doc),
            Ok(_) => None,
            Err(_) => jsonc::loads(&text).ok(),
        };
        doc.map(|doc| (doc, false)).ok_or_else(|| {
            format!(
                "{} is not a hooks file the agent reads (an object with \"{}\"); it was not changed",
                self.file.display(),
                self.member
            )
        })
    }

    /// `doc` back into the file: plain JSON whole, JSONC by the one member, read back before it is
    /// written — or the file out, when Council's hooks were all it held; whether it went.
    fn store(&self, doc: &Map<String, Value>) -> Result<bool, String> {
        let (file, text) = (self.file.display(), read(&self.file)?);
        if text.trim().is_empty() || serde_json::from_str::<Value>(&text).is_ok() {
            let whole = String::from_utf8(pretty(&Value::Object(doc.clone()))).unwrap_or_default();
            return write_or_take_out(&self.file, &whole, false);
        }
        let after = self
            .members_set(&text, doc)
            .map_err(|why| format!("{file}: {why}; it was not changed"))?;
        if jsonc::loads(&after).as_ref() != Ok(doc) {
            return Err(format!(
                "{file}: the edit would not read back as Council wrote it; it was not changed"
            ));
        }
        write_or_take_out(&self.file, &after, false)
    }

    /// `text` with the members the hooks are under set as in `doc`: the one member, or, at the top of
    /// the file, each event — those `doc` no longer has taken out.
    fn members_set(
        &self,
        text: &str,
        doc: &Map<String, Value>,
    ) -> Result<String, jsonc::Unreadable> {
        let names: Vec<String> = if self.layout == Layout::Top {
            let mut names: Vec<String> = jsonc::loads(text)?.keys().cloned().collect();
            names.extend(
                doc.keys()
                    .filter(|name| !names.contains(name))
                    .cloned()
                    .collect::<Vec<_>>(),
            );
            names
        } else {
            vec![self.member.clone()]
        };
        names.iter().try_fold(text.to_owned(), |text, name| {
            let path = [name.as_str()];
            match doc.get(name) {
                Some(value) => jsonc::set_member(&text, &path, value),
                None => jsonc::drop_member(&text, &path),
            }
        })
    }

    /// The hooks the rows run, each once, in the rows' order.
    fn named(&self) -> String {
        let mut hooks: Vec<&str> = Vec::new();
        for row in &self.rows {
            if !hooks.contains(&row.hook.as_str()) {
                hooks.push(&row.hook);
            }
        }
        hooks.join(", ")
    }
}

fn row_of(row: &Value) -> Row {
    let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
    Row {
        event: text(&row["event"]),
        matcher: row["matcher"].as_str().map(str::to_owned),
        hook: text(&row["hook"]),
        timeout: row["timeout"].as_u64().unwrap_or_default(),
    }
}

/// The start of the path of every program in this hooks root's tree: `<root>/ai-council-`.
fn marker(env: &Env) -> String {
    Places::resolve(env)
        .hooks_root
        .join("ai-council-")
        .display()
        .to_string()
}
