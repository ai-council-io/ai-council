//! "Since the last install" (HK-7.6), read off the record the previous install wrote for Council
//! (`.ai-council-install-report.json`) against the agents found now — only when the program listed
//! them: an agent not known is not an agent gone. On a first install there is no record, and
//! nothing is new.
//!
//! An agent no longer found takes Council's entries out: its own folder went with it, and this is
//! for what Council put outside that folder — the rules file in `~/Documents/Cline/Rules`, the skill
//! in `~/.agents/skills`, the block in `~/.gemini/GEMINI.md`. An agent Council no longer supports
//! (`retired-agents.json`) is never found, so the record names it gone too, whether or not it is
//! still on the machine: its target takes out what Council left, its folder included, and the
//! person is told why. It runs before the found agents install,
//! so a place two agents share is put back by the one still here. What changed is said here and in
//! the notice `council-hooks update-notice` prints at the next prompt — on a self-update this output
//! only reaches the update's log. The notice is appended to: the tree step may have written the
//! edited-files notice this same run.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;

use serde_json::Value;

use super::report::Verdicts;
use super::targets::{self, Step};
use super::Run;
use crate::agents_here::Found;
use crate::env::Env;
use crate::install::tree::NOTICE;

pub const REPORT: &str = ".ai-council-install-report.json";

pub struct Previous {
    /// `(id, name)` of every agent the previous install recorded.
    agents: Vec<(String, String)>,
    gone: Vec<(String, String)>,
}

impl Previous {
    /// `None` when the agents are not known now, or no install recorded any before.
    pub fn read(root: &Path, found: Option<&[Found]>) -> Option<Self> {
        let found = found?;
        let text = fs::read_to_string(root.join(REPORT)).ok()?;
        let doc: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
        let rows = doc["agents"].as_array().cloned().unwrap_or_default();
        let agents: Vec<(String, String)> = rows
            .iter()
            .filter_map(|agent| {
                let id = agent["id"].as_str().filter(|id| !id.is_empty())?;
                let name = agent["name"]
                    .as_str()
                    .filter(|name| !name.is_empty())
                    .unwrap_or(id);
                Some((id.to_owned(), name.to_owned()))
            })
            .collect();
        let gone = agents
            .iter()
            .filter(|(id, _)| !found.iter().any(|agent| &agent.id == id))
            .cloned()
            .collect();
        Some(Self { agents, gone })
    }

    /// Each gone agent that has a target — in the registry, or as an agent Council no longer
    /// supports — takes out what Council left for it; the sentences said.
    pub fn take_out_gone(&self, env: &Env, run: &Run) -> Vec<String> {
        let with_target = targets::every_target();
        let retired = targets::retired();
        let mut said = Vec::new();
        for (id, name) in &self.gone {
            let gone = if with_target.iter().any(|(target, _)| target == id) {
                Gone::Left(name)
            } else if let Some((_, name, why)) = retired.iter().find(|(known, ..)| known == id) {
                Gone::Retired(name, why)
            } else {
                continue;
            };
            println!("[..] {}: taking out what Council left for it", gone.why());
            let rc = targets::target(env, run, id, gone.name(), &Step::Uninstall);
            said.push(if rc == 0 {
                format!("{}, so Council took out what it had left for it.", gone.why())
            } else {
                eprintln!("[warn] {}: taking Council's entries out stopped with exit {rc}; the update goes on", gone.name());
                format!("{}; Council could not take out all it had left for it (exit {rc}, see the install's output).", gone.why())
            });
        }
        said
    }

    fn knew(&self, id: &str) -> bool {
        self.agents.iter().any(|(known, _)| known == id)
    }
}

/// Why an agent of the last install is taken out: it left the machine, or Council no longer supports
/// it (its name and the reason in the person's words).
enum Gone<'a> {
    Left(&'a str),
    Retired(&'a str, &'a str),
}

impl Gone<'_> {
    fn name(&self) -> &str {
        match self {
            Self::Left(name) | Self::Retired(name, _) => name,
        }
    }

    fn why(&self) -> String {
        match self {
            Self::Left(name) => format!("{name} is no longer on this machine"),
            Self::Retired(name, why) => format!("AI Council no longer supports {name} ({why})"),
        }
    }
}

/// The sentences of this run — the gone agents', then the new ones' — said and added to the notice.
pub fn say(
    root: &Path,
    previous: Option<&Previous>,
    gone: &[String],
    found: Option<&[Found]>,
    verdicts: &Verdicts,
) {
    let mut said = gone.to_vec();
    if let (Some(previous), Some(found)) = (previous, found) {
        said.extend(new_agents(previous, found, verdicts));
    }
    if said.is_empty() {
        return;
    }
    println!();
    println!("Since the last install:");
    for line in &said {
        println!("  - {line}");
    }
    let text: String = said.iter().map(|line| format!("{line}\n")).collect();
    let appended = OpenOptions::new()
        .create(true)
        .append(true)
        .open(root.join(NOTICE))
        .and_then(|mut file| file.write_all(text.as_bytes()));
    if let Err(error) = appended {
        eprintln!("[warn] the notice for the next session could not be written: {error}");
    }
}

fn new_agents(previous: &Previous, found: &[Found], verdicts: &Verdicts) -> Vec<String> {
    found
        .iter()
        .filter(|agent| !agent.levels.is_empty() && !previous.knew(&agent.id))
        .map(|agent| {
            let (confirmed, _) = verdicts.sort(agent);
            if confirmed.is_empty() {
                format!("{} was found on this machine since the last install, and Council could not put anything into it (see the install's output).", agent.name)
            } else {
                format!("AI Council is now also in {} ({}): the agent was found on this machine since the last install.", agent.name, confirmed.join(", "))
            }
        })
        .collect()
}
