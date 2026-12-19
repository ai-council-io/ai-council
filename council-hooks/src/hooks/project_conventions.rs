//! `project-conventions` (prompt event, injected): the project's rules for this turn, rendered by
//! mcp-server within the person's limit on the prompt channel (`rules_per_prompt`, HK-1.2), as
//! `project-conventions.sh` asked for them. In order:
//!
//! 1. only a prompt the person typed: a continuation of a turn (`Moment::Continuation`), any other
//!    event and a notice about a background task (`<task-notification>`) say nothing;
//! 2. the project; the rotation's cursor (`<session>/project-rules-cursor-<project>`);
//! 3. what the window already holds: the rulebook's record (`<marker>.versions`, written by the
//!    delivery hook) is sent as `window`; without it, what earlier prompts brought (`<marker>.by-prompt`)
//!    is sent as `held`;
//! 4. the render; a failure is told as a failed read always was (404 drops the cached project and
//!    says nothing); a session whose delivery total is spent is told once;
//! 5. the text goes to the model, is charged, and its versions are recorded where step 3 read them.
//!
//! The render asks for 8 000 characters, or for what an agent's byte-measured channel carries
//! (Codex), because a rule arrives whole or not at all.
//!
//! What it does not do: the rulebook (the delivery hook hands it over); judge which rules apply (the
//! server does); say anything where the agent's dialect has no channel to the model on the event.

use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde_json::Value;

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::event::{Event, Inbound, Moment, Reply};
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::log::HookLog;
use crate::places::Places;
use crate::project::{self, Project};
use crate::rulebook::{self, Mode};
use crate::rules_render::{self, Ask, Rendered};
use crate::{delivery, render, state, window};

const NAME: &str = "project-conventions";
/// `hook_budget 34`, inside the 35 s the registration gives it.
pub(crate) const BUDGET: Duration = Duration::from_secs(34);
/// The prompt channel's budget the bash hook asked for.
const BUDGET_CHARS: u64 = 8_000;
const TASK_NOTIFICATION: &str = "<task-notification>";

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => {
            log.input(&payload);
            if let Some(text) = turn(hook, &log, &event) {
                say(hook, &log, &event, &text);
            }
        }
        Inbound::Empty => log.step("no payload"),
    }
    log.end(0);
    0
}

/// One prompt, as far as it has been read.
struct Turn<'a> {
    hook: &'a Hook<'a>,
    log: &'a HookLog,
    event: &'a Event,
    config: Config,
    places: Places,
    budget: Budget,
}

/// What this prompt says to the model, if anything.
fn turn(hook: &Hook, log: &HookLog, event: &Event) -> Option<String> {
    if let Some(why) = silent(event) {
        log.step(why);
        return None;
    }
    let program = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let turn = Turn {
        hook,
        log,
        event,
        config: Config::load(hook.env, &config::file_beside(&program)),
        places: Places::resolve(hook.env),
        budget: Budget::from_start(Instant::now(), BUDGET, hook.env),
    };
    let dir = project::hook_dir(hook.env, &event.cwd);
    let Some(project) = find_project(&turn, &dir) else {
        log.step(&format!("no project_id for {}", project_name(hook, &dir)));
        return None;
    };
    log.step(&format!("project={}", project.id));
    if turn.config.token.is_none() {
        log.step("no auth token");
        return None;
    }
    rules(&turn, &project, &dir)
}

fn silent(event: &Event) -> Option<&'static str> {
    match event.moment {
        Moment::Prompt => {}
        Moment::Continuation => {
            return Some("the prompt event continues a turn; nothing new was typed")
        }
        _ => return Some("not a prompt the person typed"),
    }
    let notice = event
        .prompt
        .as_deref()
        .is_some_and(|p| p.starts_with(TASK_NOTIFICATION));
    notice.then_some("background-task notification — no rotation")
}

fn find_project(turn: &Turn, dir: &Path) -> Option<Project> {
    let http = Http::new(&turn.config);
    let ask = project::Ask {
        env: turn.hook.env,
        config: &turn.config,
        state_root: &turn.places.state_root,
        http: &http,
        budget: &turn.budget,
        log: turn.log,
    };
    project::resolve(&ask, dir)
}

fn project_name(hook: &Hook, dir: &Path) -> String {
    hook.env.get("AI_COUNCIL_PROJECT_NAME").map_or_else(
        || {
            dir.file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_default()
        },
        str::to_owned,
    )
}

/// Where this session keeps what the rotation and the window need; `None` without a session id —
/// then the render starts from the top every time and nothing is recorded.
struct Records {
    session_dir: PathBuf,
    cursor: PathBuf,
    /// The rulebook's record when it is there, else what earlier prompts brought.
    window: Option<PathBuf>,
    held: Option<PathBuf>,
    versions_out: PathBuf,
}

impl Records {
    fn of(turn: &Turn, project: &Project) -> Option<Self> {
        let event = turn.event;
        if event.session_id.is_empty() {
            return None;
        }
        let root = &turn.places.state_root;
        let session_dir = state::ensure_session_dir(root, &event.session_id).ok()?;
        let transcript = &event.reader.transcript;
        let own = window::Transcript {
            path: transcript,
            mark: turn.hook.compaction(),
        };
        let marker = rulebook::marker(root, &event.session_id, "", own, &project.id)?;
        let versions = suffixed(&marker, "versions");
        let (window, held) = if versions.is_file() {
            (Some(versions), None)
        } else {
            (None, Some(suffixed(&marker, "by-prompt")))
        };
        Some(Self {
            cursor: session_dir.join(format!("project-rules-cursor-{}", project.id)),
            versions_out: session_dir.join(format!(".rules-versions.{}", std::process::id())),
            session_dir,
            window,
            held,
        })
    }

    /// Where the versions this turn carried are recorded, and how.
    fn record(&self) -> Option<(&Path, Mode)> {
        let target = self.window.as_deref().or(self.held.as_deref())?;
        let mode = if target.is_file() {
            Mode::Merge
        } else {
            Mode::Replace
        };
        Some((target, mode))
    }
}

fn suffixed(path: &Path, suffix: &str) -> PathBuf {
    PathBuf::from(format!("{}.{suffix}", path.display()))
}

/// The render and what follows it: the text for the model, or nothing.
fn rules(turn: &Turn, project: &Project, dir: &Path) -> Option<String> {
    let records = Records::of(turn, project);
    let answer = asked(turn, project, records.as_ref());
    let (rendered, json) = match answer {
        Ok(answer) => answer,
        Err(status) => return failed(turn, dir, &status),
    };
    let facts = render::delivery_facts(&json);
    if facts.spent {
        turn.log
            .step("session context-delivery total spent — rules not sent");
        let session_dir = records.as_ref().map(|r| r.session_dir.as_path());
        return session_dir
            .and_then(delivery::announce_spent)
            .map(str::to_owned);
    }
    let text = rendered.text.trim_end_matches('\n').to_owned();
    if text.is_empty() {
        turn.log.step("the render had nothing to say");
        return None;
    }
    if let Some(records) = &records {
        keep(records, &rendered, &text, facts.counts);
    }
    Some(text)
}

/// Printed, so held: the cursor moves, the count is charged, and what this turn carried is in the
/// window at the version it carried.
fn keep(records: &Records, rendered: &Rendered, text: &str, counts: bool) {
    if let Some(next) = &rendered.next_cursor {
        let _ = fs::write(&records.cursor, next);
    }
    delivery::charge(&records.session_dir, text.chars().count() as u64, counts);
    if let (Some(rows), Some((target, mode))) = (&rendered.versions, records.record()) {
        if fs::write(&records.versions_out, rows).is_ok() {
            rulebook::commit_versions(&records.versions_out, target, mode);
        }
    }
    let _ = fs::remove_file(&records.versions_out);
}

/// `hook_render_project_rules` on the prompt channel: the answer, or the status the failure is
/// told by ("000" when nothing answered).
fn asked(
    turn: &Turn,
    project: &Project,
    records: Option<&Records>,
) -> Result<(Rendered, Value), String> {
    let body = rules_body(turn, project, records).to_string();
    let url = format!(
        "{}/hooks/project-rules",
        project::mcp_endpoint(turn.hook.env, &turn.config)
    );
    let sent = Http::new(&turn.config).post_json_retrying(&url, &body, &turn.budget);
    let answer = match sent {
        Ok(answer) if (200..300).contains(&answer.status) => answer,
        Ok(answer) => return Err(answer.status.to_string()),
        Err(_) => return Err("000".to_owned()),
    };
    let json: Value = serde_json::from_str(&answer.body).unwrap_or(Value::Null);
    let Some(rendered) = rules_render::read_answer(&json, records.is_some()) else {
        turn.log
            .step("project rules: the answer was not a render — not delivered");
        return Err("200-not-a-render".to_owned());
    };
    Ok((rendered, json))
}

fn rules_body(turn: &Turn, project: &Project, records: Option<&Records>) -> Value {
    let env = turn.hook.env;
    let max_age = env
        .get("AI_COUNCIL_DELIVERY_LIMITS_TTL_S")
        .and_then(|v| v.parse().ok());
    let spent = records.map_or(0, |r| render::spent_so_far(&r.session_dir));
    let mut body = rules_render::body(&Ask {
        project: &project.id,
        budget: budget_chars(turn.hook),
        channel: "rules_per_prompt",
        spent,
        limits_max_age: max_age,
        cursor: records.map(|r| r.cursor.as_path()),
        window: records.and_then(|r| r.window.as_deref()),
        held: records.and_then(|r| r.held.as_deref()),
    });
    if !turn.event.session_id.is_empty() {
        body["session_id"] = Value::String(turn.event.session_id.clone());
    }
    body
}

/// 8 000 characters, or fewer where the agent's channel is measured in bytes and would cut a longer
/// text in its middle. A side of a call that carries nothing (Factory Droid) says nothing about the
/// prompt, whose text that agent carries whole.
fn budget_chars(hook: &Hook) -> u64 {
    hook.channels()
        .filter(|c| c.beside.carries_any())
        .map_or(BUDGET_CHARS, |c| c.beside.chars_to_ask().min(BUDGET_CHARS))
}

/// `hook_handle_read_failure`: a 404 drops the project's cached resolution and says nothing; the
/// rest are told to the model.
fn failed(turn: &Turn, dir: &Path, status: &str) -> Option<String> {
    let name = project_name(turn.hook, dir);
    if status == "404" {
        let cache = project::resolution_file(&turn.places.state_root, dir, &name);
        let _ = fs::remove_file(cache);
        turn.log.step(&format!(
            "404 → invalidated project cache for {name}; staying silent"
        ));
        return None;
    }
    let timeout = turn
        .hook
        .env
        .get("AI_COUNCIL_TIMEOUT")
        .unwrap_or("5")
        .to_owned();
    let log_file = turn.places.log_file.display().to_string();
    let endpoint = project::mcp_endpoint(turn.hook.env, &turn.config);
    let calling = delivery::Calling {
        retries: turn.config.retries,
        timeout: &timeout,
        log_file: &log_file,
        away: delivery::remembered_away(&turn.config, &endpoint),
    };
    let scope = format!("Project-scope conventions for {name}");
    let notice = delivery::read_failure_notice(&scope, status, &calling)?;
    Some(notice.trim_end_matches('\n').to_owned())
}

/// The text through the agent's own answer on this event, where it has a channel to the model.
fn say(hook: &Hook, log: &HookLog, event: &Event, text: &str) {
    let Some(answer) = hook.render(&event.name, &Reply::text(text)) else {
        return log.step(&format!("no channel to the model on {}", event.name));
    };
    log.output(text, None);
    let _ = io::stdout().write_all(answer.as_bytes());
}
