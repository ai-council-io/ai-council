//! What this install left, told to Council (HK-7.4, HK-D11): the person sees it in Profile → My
//! computers, the platform administrator in System Health → Machines.
//!
//! Two files, two readers of one judgement: a level a target promised and did not confirm, or wrote
//! and said works only partly, is a problem of this computer — its sentence goes to
//! `.ai-council-install-refused` (the name is older than `partly`, and readers on the machine know
//! it), which
//! `install-status` says to the person and `report-machine` sends to Council with the other
//! problems; and `.ai-council-install-report.json` holds every agent Council installs into, what
//! was installed, what is missing and why, the levels installed and never checked in a live agent
//! (`not_checked_live` — never among what it lacks), and how much of each of Council's functions
//! works there (`functions`, in the person's words — `crate::functions`). Where the agents are not known, none are
//! reported, and the problems say why.

use std::fs;
use std::path::Path;

use serde_json::json;

use super::report::{missing_why, Verdicts};
use super::since::REPORT;
use crate::agents_here::Found;
use crate::env::Env;
use crate::functions;

const REFUSED: &str = ".ai-council-install-refused";

pub fn write(env: &Env, root: &Path, found: Option<&[Found]>, verdicts: &Verdicts) {
    let mut agents = Vec::new();
    let mut refused = String::new();
    let installed = found
        .unwrap_or_default()
        .iter()
        .filter(|agent| !agent.levels.is_empty());
    for agent in installed {
        let (row, said) = agent_row(agent, verdicts);
        agents.push(row);
        refused.push_str(&said);
    }
    keep_refused(root, &refused);
    let report = json!({ "agents": agents }).to_string();
    if replace(&root.join(REPORT), &report).is_err() {
        let at = root.join(REPORT);
        eprintln!(
            "[warn] what this install left could not be written for Council ({})",
            at.display()
        );
        return;
    }
    println!();
    let _ = crate::report_machine::run(env, &[]);
}

/// The sentences of the levels not written or working partly, for `install-status` and
/// `report-machine`; none, no file.
fn keep_refused(root: &Path, refused: &str) {
    let path = root.join(REFUSED);
    let kept = if refused.is_empty() {
        match fs::remove_file(&path) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => Err(error),
            _ => Ok(()),
        }
    } else {
        replace(&path, refused)
    };
    if let Err(error) = kept {
        eprintln!("[warn] {} could not be written: {error}", path.display());
    }
}

/// The agent's record for Council, and the sentences of the levels its target did not write or
/// said work only partly.
fn agent_row(agent: &Found, verdicts: &Verdicts) -> (serde_json::Value, String) {
    let (confirmed, unwritten) = verdicts.sort(agent);
    let (mut missing, unchecked) = lacking(agent, &confirmed);
    let mut said = String::new();
    for (level, why) in verdicts.partly(agent) {
        missing.push(format!("{level}: works partly — {}", clean(&why)));
        let noun = level_noun(&level);
        said.push_str(&format!(
            "{} has Council's {noun}, but it works only partly: {why}\n",
            agent.name
        ));
    }
    for (level, why) in &unwritten {
        missing.push(format!("{level}: not installed — {}", clean(why)));
        let noun = level_noun(level);
        said.push_str(&format!(
            "{} runs without Council's {noun} — the install could not write it: {why}\n",
            agent.name
        ));
    }
    let row = json!({
        "id": agent.id, "name": agent.name, "installed": confirmed,
        "missing": missing, "not_checked_live": unchecked,
        "functions": functions(agent, &confirmed),
    });
    (row, said)
}

/// What the agent goes without — the levels Council does not install, the hooks it cannot run — and
/// the levels installed and never checked in a live agent (said of an installed level only).
fn lacking(agent: &Found, confirmed: &[String]) -> (Vec<String>, Vec<String>) {
    let mut missing: Vec<String> = agent
        .missing
        .iter()
        .map(|(level, why)| format!("{level}: {}", missing_why(why)))
        .collect();
    let mut unchecked = Vec::new();
    for (hook, gap, why) in &agent.lacks {
        if hook == "hooks" {
            if confirmed.iter().any(|level| level == "hooks") {
                unchecked.push(format!("hooks: {}", clean(why)));
            }
        } else {
            missing.push(clean(&functions::technical(hook, *gap, why)));
        }
    }
    (missing, unchecked)
}

/// What each of Council's functions does in the agent, in the person's words, where its hooks were
/// confirmed installed; none where they were not — the hooks level then says why.
fn functions(agent: &Found, confirmed: &[String]) -> Vec<serde_json::Value> {
    if !confirmed.iter().any(|level| level == "hooks") {
        return Vec::new();
    }
    functions::of_agent(agent)
        .into_iter()
        .map(|standing| {
            json!({
                "id": standing.function.id(), "name": standing.function.name(),
                "what": standing.function.what(), "state": standing.state.label(),
                "why": standing.why.iter().map(|why| clean(why)).collect::<Vec<_>>(),
            })
        })
        .collect()
}

/// Council's record joins a list with `|`, so a why carries none.
fn clean(why: &str) -> String {
    why.replace('|', "/")
}

/// The level as the person's sentence names it.
fn level_noun(level: &str) -> &str {
    match level {
        "mcp" => "MCP server",
        "rules" => "block in the rules file",
        other => other,
    }
}

/// `path` replaced whole by a rename: its readers never meet half a file.
fn replace(path: &Path, text: &str) -> std::io::Result<()> {
    let staged = path.with_extension(format!("{}.tmp", std::process::id()));
    fs::write(&staged, text).and_then(|()| fs::rename(&staged, path))
}
