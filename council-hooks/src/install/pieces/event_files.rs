//! Council's hooks in an agent that runs one file per event from a directory (Cline: `PreToolUse`,
//! `TaskStart`, … in `~/Documents/Cline/Hooks`): one file of Council's for each event of
//! `install.hooks.rows`, named after it — the `#!` line `<program> hook-file` and, after it, the
//! event's registration as JSON (`{"agent", "event", "hooks": [{hook, matcher?, timeout}]}`), which
//! `council-hooks hook-file` reads (`hook_file.rs`). Cline reads the `#!` line itself, splits it at
//! spaces and runs it with the file's path last, on every OS; the file is also made executable, for a
//! host that runs it directly.
//!
//! What it does not do: replace a file of the person's — a file of that name that is not Council's is
//! left as it is and the event named in the refusal — or write a `#!` line Cline would split: a
//! program path with a space in it is refused in words. Only Council's own files are taken out.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{json, Value};

use crate::env::Env;
use crate::install::files::write_keeping_mode;

const MARK: &str = " hook-file\n";

pub struct EventFiles {
    dir: PathBuf,
    agent: String,
    /// Each event's rows, in the order the registry lists them.
    events: BTreeMap<String, Vec<Value>>,
}

impl EventFiles {
    /// The files the registry gives `record`, in its hooks directory `place`.
    pub fn of(record: &Value, place: &Path) -> Self {
        let mut events: BTreeMap<String, Vec<Value>> = BTreeMap::new();
        for row in record["install"]["hooks"]["rows"]
            .as_array()
            .into_iter()
            .flatten()
        {
            let mut hook = json!({"hook": row["hook"], "timeout": row["timeout"]});
            if let Some(matcher) = row["matcher"].as_str() {
                hook["matcher"] = json!(matcher);
            }
            let event = row["event"].as_str().unwrap_or_default().to_owned();
            events.entry(event).or_default().push(hook);
        }
        Self {
            dir: place.to_path_buf(),
            agent: record["id"].as_str().unwrap_or_default().to_owned(),
            events,
        }
    }

    pub fn describe(&self) -> Vec<String> {
        let names: Vec<&str> = self.events.keys().map(String::as_str).collect();
        vec![format!(
            "      hooks     {} (a file per event: {})",
            self.dir.display(),
            names.join(", ")
        )]
    }

    /// Each event's file in place; nothing changes where it is there as it would be written.
    pub fn put(&self, env: &Env) -> Result<String, String> {
        let program = self.program_for_the_line(env)?;
        self.refuse_the_person_s_files()?;
        let mut changed = Vec::new();
        for (event, hooks) in &self.events {
            let path = self.dir.join(event);
            let body = json!({"agent": self.agent, "event": event, "hooks": hooks});
            let text = format!("#!{program}{MARK}{body:#}\n");
            if fs::read_to_string(&path).ok().as_deref() == Some(text.as_str()) {
                continue;
            }
            write_keeping_mode(&path, &text, false)?;
            executable(&path)?;
            changed.push(event.as_str());
        }
        let dir = self.dir.display();
        match changed.is_empty() {
            true => Ok(format!("{dir}: Council's hook files already in place")),
            false => Ok(format!(
                "{dir}: Council's hook files put in ({})",
                changed.join(", ")
            )),
        }
    }

    /// The program's path as the `#!` line names it, refused when Cline would split it.
    fn program_for_the_line(&self, env: &Env) -> Result<String, String> {
        let program = crate::install::claude_code::program(env)
            .display()
            .to_string();
        if program.chars().any(char::is_whitespace) {
            return Err(format!(
                "{}: the hook program's path {program} has a space in it, and Cline splits a hook \
                 file's #! line at spaces, so no hook file was written",
                self.dir.display()
            ));
        }
        Ok(program)
    }

    /// Refused when a file of an event Council writes is there and is not Council's.
    fn refuse_the_person_s_files(&self) -> Result<(), String> {
        let foreign: Vec<&str> = self
            .events
            .keys()
            .filter(|event| is_foreign(&self.dir.join(event)))
            .map(String::as_str)
            .collect();
        if foreign.is_empty() {
            return Ok(());
        }
        Err(format!(
            "{}: {} already there and not Council's, so Council's hooks were not put in — move \
             them aside and install again",
            self.dir.display(),
            foreign.join(", ")
        ))
    }

    /// The file of each event.
    pub fn files(&self) -> Vec<PathBuf> {
        self.events
            .keys()
            .map(|event| self.dir.join(event))
            .collect()
    }

    /// Council's files out; a file of the person's of the same name stays.
    pub fn drop(&self) -> Result<String, String> {
        let ours: Vec<PathBuf> = self
            .events
            .keys()
            .map(|event| self.dir.join(event))
            .filter(|path| is_ours(path))
            .collect();
        let dir = self.dir.display();
        if ours.is_empty() {
            return Ok(format!("{dir}: no hook file of Council's"));
        }
        for path in &ours {
            fs::remove_file(path)
                .map_err(|error| format!("could not remove {}: {error}", path.display()))?;
        }
        Ok(format!("{dir}: Council's hook files taken out"))
    }
}

/// Whether `path` is a hook file Council wrote: its `#!` line runs `hook-file`.
fn is_ours(path: &Path) -> bool {
    fs::read_to_string(path)
        .ok()
        .and_then(|text| text.split_once('\n').map(|(first, _)| format!("{first}\n")))
        .is_some_and(|first| first.starts_with("#!") && first.ends_with(MARK))
}

fn is_foreign(path: &Path) -> bool {
    path.exists() && !is_ours(path)
}

#[cfg(unix)]
fn executable(path: &Path) -> Result<(), String> {
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(path, fs::Permissions::from_mode(0o755))
        .map_err(|error| format!("could not make {} executable: {error}", path.display()))
}

#[cfg(not(unix))]
fn executable(_path: &Path) -> Result<(), String> {
    Ok(())
}
