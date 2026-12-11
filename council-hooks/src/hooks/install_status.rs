//! `install-status` (SessionStart, injected): tell the PERSON in the session that this machine's
//! Council install is in trouble — the last self-update did not complete, or the install could not
//! write a level it promised an agent (an MCP server, a hook, a skill, a rules block), or wrote one
//! that works only partly (an MCP server whose calls are not linked to the session). Silent when
//! neither holds (defects 59b22e37 and 7c651673, HK-7.4, HK-7.5).
//!
//! The answer is a line for the person only (`Reply::said_only`): Claude Code shows `systemMessage`
//! to the person and not to the model; Codex `exec` and Qwen `-p` show it to nobody
//! (`knowledge/note/58c685029c8a42b0911ac5bd0978259e`), so only Claude Code registers this hook and
//! every other agent names it in `LACKS`. Every agent's person sees the same sentences in Council
//! (Profile → My computers): `report-machine` sends `problems`, so the session line and Council's
//! record of the computer come from one judgement (HK-D11).
//!
//! What it does not say: that the hook program cannot run here — a program that runs cannot say
//! that. The installer refuses such a machine instead (HK-D8), and a self-update the installer
//! refused is `update-failed`, said here by the program still in place.
//!
//! What it reads, and who writes it — nothing else, no network:
//!   `.self-update-status`          `last_run=… verdict=… <detail>` (`self-update`)
//!   `.ai-council-install-refused`  one sentence per level an agent did not get, or got only in
//!                                  part (the installer)

use std::fs;
use std::io::{self, Write};
use std::path::Path;

use crate::env::Env;
use crate::event::{Inbound, Reply};
use crate::hook::{read_stdin, Hook};
use crate::log::HookLog;
use crate::places::Places;

use super::self_update::{LOG, STATUS};

const NAME: &str = "install-status";
const REFUSED: &str = ".ai-council-install-refused";

/// The verdicts of `self_update.rs` that are trouble: an update did not take, or cannot happen on
/// this machine. Every verdict it writes is in exactly one of the two lists (its test reads the
/// words off the calls there).
pub const UPDATE_TROUBLE: &[&str] = &[
    "update-failed",
    "digest-mismatch",
    "installer-unreachable",
    "bad-digest",
    "incomplete-state",
];

/// Not trouble: `unreachable` — Council not answering at session start is a fact about the network
/// now, and the hooks that talk to Council say it — and `locked`, another update running.
pub const UPDATE_QUIET: &[&str] = &[
    "up-to-date",
    "updated",
    "updating",
    "pending",
    "disabled",
    "link-mode",
    "locked",
    "not-installed",
    "unreachable",
];

/// Only these two ran the installer, and the self-update keeps its output.
const RAN_THE_INSTALLER: &[&str] = &["update-failed", "digest-mismatch"];

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let problems = problems(hook.env);
    if problems.is_empty() {
        return 0;
    }
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    let event = match hook.read(&payload) {
        Inbound::StepAside(caller) => {
            log.step(&hook.step_aside_line(&caller));
            log.end(0);
            return 0;
        }
        Inbound::Event(event) => event.name,
        Inbound::Empty => String::new(),
    };
    log.input(&payload);
    let said = spoken(&problems);
    let reply = Reply::said_only(said.as_str());
    match hook.render(&event, &reply).filter(|out| !out.is_empty()) {
        Some(answer) => {
            log.step(&format!("told the person: {said}"));
            log.output(answer.trim_end(), None);
            let _ = io::stdout().write_all(answer.as_bytes());
        }
        None => log.step(&format!(
            "no channel to the person on {event}; nothing said"
        )),
    }
    log.end(0);
    0
}

/// The sentences of this machine's trouble, without the "AI Council: " lead — the person's line
/// and the `problems` Council is told.
pub fn problems(env: &Env) -> Vec<String> {
    let root = Places::resolve(env).hooks_root;
    let mut lines: Vec<String> = update_trouble(&root).into_iter().collect();
    lines.extend(refused_levels(&root));
    lines
}

/// The line the person reads: each sentence led by "AI Council: ", one line.
pub fn spoken(problems: &[String]) -> String {
    problems
        .iter()
        .map(|line| format!("AI Council: {line}"))
        .collect::<Vec<_>>()
        .join(" ")
}

fn update_trouble(root: &Path) -> Option<String> {
    let text = fs::read_to_string(root.join(STATUS)).ok()?;
    let line = text.lines().next().unwrap_or("");
    let (head, verdict) = line.split_once("verdict=")?;
    let word = verdict.split(' ').next().unwrap_or("");
    if !UPDATE_TROUBLE.contains(&word) {
        return None;
    }
    let when = head.trim().trim_start_matches("last_run=");
    let mut said = format!(
        "the hooks did not update themselves ({}, {}); they stay as they were installed.",
        plain(verdict),
        plain(when)
    );
    if RAN_THE_INSTALLER.contains(&word) {
        let log = root.join(LOG).display().to_string();
        said.push_str(&format!(" The installer output is in {}.", plain(&log)));
    }
    Some(said)
}

/// The levels the last install could not write or wrote working partly, one sentence each, as the
/// installer wrote them.
fn refused_levels(root: &Path) -> Vec<String> {
    let text = fs::read_to_string(root.join(REFUSED)).unwrap_or_default();
    text.lines()
        .filter(|line| !line.is_empty())
        .map(|line| format!("{}.", plain(line.trim_end_matches('.'))))
        .collect()
}

/// A record's text as one readable line: line breaks and tabs become spaces, other control
/// characters go. Quotes and backslashes stay — the JSON encoder carries them.
fn plain(text: &str) -> String {
    text.chars()
        .filter_map(|c| match c {
            '\n' | '\r' | '\t' => Some(' '),
            c if c.is_control() => None,
            c => Some(c),
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::plain;

    #[test]
    fn a_record_s_text_becomes_one_line() {
        assert_eq!(plain("a\nb\tc\u{1}d\"e\\"), "a b cd\"e\\");
    }
}
