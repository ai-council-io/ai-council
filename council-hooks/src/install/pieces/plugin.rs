//! Council's plugin in an agent that runs plugins in its own process (pi and oh-my-pi load
//! `extensions/*/index.js`, opencode V2 `plugins/*/index.js`): two files of Council's own in
//! `<levels.hooks.place>/ai-council/` —
//! - `index.js`, the agent's plugin from Council's package (`install.hooks.plugin`), copied byte for
//!   byte: a link into a working tree would make every edit of the file live in the agent;
//! - `registration.json`, what the plugin runs: the hook program, the agent it names (`--agent`),
//!   the time limit of one hook (`install.hooks.timeout_s`) and the hooks of each event
//!   (`install.hooks.events`, in the order the plugin runs them).
//!
//! An agent that loads single files from its plugins directory and not directories (Kilo Code,
//! `install.hooks.single_file`) gets the same two files in the directory itself, as `ai-council.js`
//! and `ai-council.json`. An agent whose plugin is a package of several files (OpenClaw's
//! `package.json` and `openclaw.plugin.json`) names them in `install.hooks.with`: each is copied from
//! Council's package beside `index.js`, byte for byte, and taken out with it.
//!
//! What it does not do: touch the agent's settings, or take out anything else in the directory —
//! a file the person put there keeps it.

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{json, Value};

use crate::env::Env;
use crate::install::files::{pretty, write_keeping_mode};
use crate::places::Places;

const FILES: [&str; 2] = ["index.js", "registration.json"];
/// The two files where they lie in the plugins directory itself (`install.hooks.single_file`).
const SINGLE_FILES: [&str; 2] = ["ai-council.js", "ai-council.json"];

pub struct Plugin {
    /// Where Council's two files lie: its own directory in the agent's plugins directory, or that
    /// directory itself for an agent that loads single files.
    dir: PathBuf,
    files: [&'static str; 2],
    /// Whether `dir` is Council's own, to be taken out with the files when nothing else is in it.
    own_dir: bool,
    /// The plugin's file under Council's package.
    source: String,
    /// The package's other files under Council's package (`install.hooks.with`), copied beside it.
    with: Vec<String>,
    agent: String,
    timeout_s: Value,
    events: Value,
    note: String,
    /// What the person must do themselves for the agent to load the plugin (`install.hooks.act`).
    act: String,
}

impl Plugin {
    /// The plugin the registry gives `record`, in its plugins directory `place`.
    pub fn of(record: &Value, place: &Path) -> Self {
        let entry = &record["install"]["hooks"];
        let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
        let single = entry["single_file"] == true;
        Self {
            dir: match single {
                true => place.to_path_buf(),
                false => place.join(super::server::SERVER),
            },
            files: if single { SINGLE_FILES } else { FILES },
            own_dir: !single,
            source: text(&entry["plugin"]),
            with: crate::agents::strings(&entry["with"])
                .unwrap_or_default()
                .into_iter()
                .map(str::to_owned)
                .collect(),
            agent: text(&record["id"]),
            timeout_s: entry["timeout_s"].clone(),
            events: entry["events"].clone(),
            note: text(&entry["note"]),
            act: text(&entry["act"]),
        }
    }

    pub fn act(&self) -> &str {
        &self.act
    }

    pub fn describe(&self) -> Vec<String> {
        let what = if self.note.is_empty() {
            "Council's plugin"
        } else {
            &self.note
        };
        vec![format!("      hooks     {} ({what})", self.dir.display())]
    }

    /// Council's two files in place; nothing changes when they are there as they would be written.
    pub fn put(&self, env: &Env) -> Result<String, String> {
        let dir = self.dir.display();
        let mut wanted = vec![
            (self.files[0].to_owned(), self.shipped(env, &self.source)?),
            (self.files[1].to_owned(), self.registration(env)),
        ];
        for source in &self.with {
            wanted.push((file_name(source), self.shipped(env, source)?));
        }
        let changed: Vec<&(String, String)> = wanted
            .iter()
            .filter(|(name, text)| {
                fs::read_to_string(self.dir.join(name)).ok().as_ref() != Some(text)
            })
            .collect();
        if changed.is_empty() {
            return Ok(format!("{dir}: Council's plugin already in place"));
        }
        for (name, text) in changed {
            write_keeping_mode(&self.dir.join(name), text, false)?;
        }
        let events: Vec<&str> = self
            .events
            .as_object()
            .map(|events| events.keys().map(String::as_str).collect())
            .unwrap_or_default();
        Ok(format!(
            "{dir}: Council's plugin put in (hooks on {})",
            events.join(", ")
        ))
    }

    /// A shipped file of the plugin, as Council's tree holds it; refused when the tree has none.
    fn shipped(&self, env: &Env, source: &str) -> Result<String, String> {
        let source = Places::resolve(env)
            .hooks_root
            .join("ai-council-conventions")
            .join(source);
        fs::read_to_string(&source).map_err(|_| {
            format!(
                "{} is missing, so Council's plugin was not put in {}",
                source.display(),
                self.dir.display()
            )
        })
    }

    /// `registration.json`: the program, the agent it names, the time limit and each event's hooks.
    fn registration(&self, env: &Env) -> String {
        let registration = json!({
            "program": crate::install::claude_code::program(env).display().to_string(),
            "agent": self.agent,
            "timeout_s": self.timeout_s,
            "hooks": self.events,
        });
        String::from_utf8(pretty(&registration)).unwrap_or_default()
    }

    /// Council's two files out; Council's own directory goes when nothing else is left in it.
    /// Council's two files.
    pub fn files(&self) -> Vec<PathBuf> {
        self.files.iter().map(|name| self.dir.join(name)).collect()
    }

    pub fn drop(&self) -> Result<String, String> {
        let dir = self.dir.display();
        let names = self.files.iter().map(|name| (*name).to_owned());
        let present: Vec<PathBuf> = names
            .chain(self.with.iter().map(|source| file_name(source)))
            .map(|name| self.dir.join(name))
            .filter(|path| path.is_file())
            .collect();
        if present.is_empty() {
            return Ok(format!("{dir}: no Council plugin"));
        }
        for path in &present {
            fs::remove_file(path)
                .map_err(|error| format!("could not remove {}: {error}", path.display()))?;
        }
        if !self.own_dir {
            return Ok(format!("{dir}: Council's plugin taken out"));
        }
        let empty = fs::read_dir(&self.dir).is_ok_and(|mut entries| entries.next().is_none());
        if !empty {
            return Ok(format!("{dir}: Council's files taken out, the rest kept"));
        }
        fs::remove_dir(&self.dir).map_err(|error| format!("could not remove {dir}: {error}"))?;
        Ok(format!("{dir}: Council's plugin taken out"))
    }
}

/// The name a shipped file of the plugin lies under in the agent's directory: its own last part.
fn file_name(source: &str) -> String {
    Path::new(source).file_name().map_or_else(
        || source.to_owned(),
        |name| name.to_string_lossy().into_owned(),
    )
}
