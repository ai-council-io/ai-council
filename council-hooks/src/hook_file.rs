//! `council-hooks hook-file <file>`: the hooks of one event, for an agent that runs one command per
//! event and no list (Cline runs one file per event, `#!<program> hook-file`, with the file's path
//! last). The file is the registration: after its `#!` line, JSON naming the agent and the event's
//! hooks — `{"agent", "event", "hooks": [{"hook", "matcher"?, "timeout"}]}`, written by the
//! installer (`install/pieces/event_files.rs`).
//!
//! It reads the payload once, keeps the rows whose `matcher` (a regex) matches the tool the agent's
//! adapter reads in it — a row with a matcher is skipped on an event with no tool — and runs each kept
//! hook as `council-hooks --agent <agent> <hook>` with the payload on stdin, all at once, as an agent
//! with a list runs its hooks; each gets its row's timeout, and one that runs past it is killed with
//! its process group (`child.rs`). The answers, in the rows' order, become the one answer the agent
//! reads through its adapter's `merge`.
//!
//! What it does not do: run a hook in its own process (a hook writes its answer to stdout and may
//! detach a copy of the program), or answer for a hook that failed — that hook's answer is empty and
//! its words go to stderr, as the agent would have shown them.

use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::thread;
use std::time::Duration;

use regex_lite::Regex;
use serde_json::Value;

use crate::adapters;
use crate::child;
use crate::env::Env;
use crate::event::Inbound;

pub const SUBCOMMAND: &str = "hook-file";

/// One hook a registration file lists.
struct Row {
    hook: String,
    matcher: Option<String>,
    timeout: Duration,
}

pub fn run(_env: &Env, args: &[String]) -> i32 {
    match run_file(args) {
        Ok(answer) => {
            print!("{answer}");
            0
        }
        Err(why) => {
            eprintln!("council-hooks {SUBCOMMAND}: {why}");
            1
        }
    }
}

/// The one answer of the hooks the file names, or why they could not be run.
fn run_file(args: &[String]) -> Result<String, String> {
    let file = args
        .last()
        .ok_or("the hook file's path is its last argument")?;
    let (agent, rows) = read_registration(Path::new(file))?;
    let (_, dialect) = adapters::for_agent(&agent)?;
    let mut payload = Vec::new();
    let _ = io::stdin().read_to_end(&mut payload);
    let tool = match dialect.read(&String::from_utf8_lossy(&payload)) {
        Inbound::Event(event) => event.tool.map(|tool| tool.name),
        _ => None,
    };
    let kept: Vec<Row> = rows
        .into_iter()
        .filter(|row| matches(row.matcher.as_deref(), tool.as_deref()))
        .collect();
    let program =
        std::env::current_exe().map_err(|error| format!("cannot name this program: {error}"))?;
    let answers = run_all(&program, &agent, &kept, &payload);
    Ok(dialect.merge(&answers))
}

/// Whether a row runs on this call: no matcher always does; a matcher needs a tool name it matches.
fn matches(matcher: Option<&str>, tool: Option<&str>) -> bool {
    let Some(matcher) = matcher else {
        return true;
    };
    let (Some(tool), Ok(pattern)) = (tool, Regex::new(matcher)) else {
        return false;
    };
    pattern.is_match(tool)
}

/// Each row's hook at once, the payload on its stdin; what each printed, in the rows' order.
fn run_all(program: &Path, agent: &str, rows: &[Row], payload: &[u8]) -> Vec<String> {
    let runs: Vec<_> = rows
        .iter()
        .map(|row| {
            let (program, agent, payload) =
                (program.to_path_buf(), agent.to_owned(), payload.to_vec());
            let (hook, timeout) = (row.hook.clone(), row.timeout);
            thread::spawn(move || one(&program, &agent, &hook, &payload, timeout))
        })
        .collect();
    runs.into_iter()
        .map(|run| run.join().unwrap_or_default())
        .collect()
}

fn one(program: &PathBuf, agent: &str, hook: &str, payload: &[u8], timeout: Duration) -> String {
    let mut command = Command::new(program);
    command.args(["--agent", agent, hook]);
    match child::capture_fed_within(&mut command, payload, timeout) {
        Ok(captured) => {
            if !captured.stderr.is_empty() {
                eprint!("{}", String::from_utf8_lossy(&captured.stderr));
            }
            String::from_utf8_lossy(&captured.stdout).into_owned()
        }
        Err(child::NoAnswer::Unfinished) => {
            eprintln!(
                "council-hooks {SUBCOMMAND}: {hook} ran past its {} s and was stopped",
                timeout.as_secs()
            );
            String::new()
        }
        Err(child::NoAnswer::NotStarted(why)) => {
            eprintln!("council-hooks {SUBCOMMAND}: {hook} did not start: {why}");
            String::new()
        }
    }
}

/// The agent and the rows of a registration file: its text after the `#!` line, as JSON.
fn read_registration(file: &Path) -> Result<(String, Vec<Row>), String> {
    let text = fs::read_to_string(file)
        .map_err(|error| format!("cannot read the hook file {}: {error}", file.display()))?;
    let body = text.split_once('\n').map_or("", |(_, rest)| rest);
    let doc: Value = serde_json::from_str(body).map_err(|error| {
        format!(
            "{} is not a hook file of Council's: after its #! line, {error}",
            file.display()
        )
    })?;
    let agent = doc["agent"].as_str().unwrap_or_default().to_owned();
    if agent.is_empty() {
        return Err(format!("{} names no agent", file.display()));
    }
    let rows = doc["hooks"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default()
        .iter()
        .filter_map(|row| {
            Some(Row {
                hook: row["hook"].as_str()?.to_owned(),
                matcher: row["matcher"].as_str().map(str::to_owned),
                timeout: Duration::from_secs(row["timeout"].as_u64().unwrap_or(10)),
            })
        })
        .collect();
    Ok((agent, rows))
}
