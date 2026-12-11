//! `task-note` (session start, injected): inside a task stand, the task's working note from Council
//! (`GET /api/v1/tasks/<id>/note`), as `task-note.sh` printed it, so a new session on the task sees
//! where the previous one stopped (AM-12.2).
//!
//! The task is named by `AI_COUNCIL_TASK_ID`, which the stand stamps; without it the hook leaves
//! before its log is opened — every console session is that case, and "not in a task" is not "this
//! task has no note". An empty note says nothing; a failed read says so as `hook_handle_read_failure`
//! did. The wait ends inside 9 s, 1 s under the 10 s the registration allows.
//!
//! What it does not do: say a note is stale, or check it against the code — it is scratch state.

use std::io::{self, Write};
use std::time::{Duration, Instant};

use serde_json::Value;

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::delivery::{self, Calling};
use crate::event::{Inbound, Reply};
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::json::field;
use crate::log::HookLog;
use crate::places::Places;

const NAME: &str = "task-note";
pub(crate) const ALLOWANCE: Duration = Duration::from_secs(9);

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let Some(task) = hook.env.get("AI_COUNCIL_TASK_ID").map(str::to_owned) else {
        return 0;
    };
    let started = Instant::now();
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
    log.step(&format!("task={task}"));
    let text = read_note(hook, &log, &task, started);
    if let Some(text) = text.filter(|text| !text.is_empty()) {
        if let Some(answer) = hook.render(&event, &Reply::text(text.clone())) {
            log.output(&text, None);
            let _ = io::stdout().write_all(answer.as_bytes());
        }
    }
    log.end(0);
    0
}

/// What the agent is to read: the note, the notice of a failed read, or `None` for nothing to say.
fn read_note(hook: &Hook, log: &HookLog, task: &str, started: Instant) -> Option<String> {
    let program = std::env::current_exe().unwrap_or_default();
    let config = Config::load(hook.env, &config::file_beside(&program));
    if config.token.is_none() {
        log.step("no auth token");
        return None;
    }
    let budget = Budget::from_start(started, ALLOWANCE, hook.env);
    let url = format!("{}/api/v1/tasks/{task}/note", config.api_url);
    let status = match Http::new(&config).get_retrying(&url, &budget) {
        Ok(answer) if (200..300).contains(&answer.status) => return message(log, &answer.body),
        Ok(answer) => answer.status.to_string(),
        Err(_) => "000".to_owned(),
    };
    log.step(&format!("the note was not read (HTTP {status})"));
    let timeout = hook.env.get("AI_COUNCIL_TIMEOUT").unwrap_or("5").to_owned();
    let log_file = Places::resolve(hook.env).log_file.display().to_string();
    let calling = Calling {
        retries: config.retries,
        timeout: &timeout,
        log_file: &log_file,
        away: delivery::remembered_away(&config, &url),
    };
    delivery::read_failure_notice(&format!("Working note for task {task}"), &status, &calling)
}

/// The note as the agent reads it, or `None` when the task has none. Trailing newlines go, as
/// `$(hook_json_field …)` dropped them.
fn message(log: &HookLog, body: &str) -> Option<String> {
    let doc: Value = serde_json::from_str(body).unwrap_or(Value::Null);
    let note = field(&doc, "note");
    let note = note.trim_end_matches('\n');
    if note.is_empty() {
        log.step("task has no working note");
        return None;
    }
    let updated = field(&doc, "updated_at");
    let updated = updated.trim_end_matches('\n');
    let when = if updated.is_empty() {
        "unknown"
    } else {
        updated
    };
    Some(format!(
        "Working note for this task (written {when}) — where the previous session stopped.\n\
         This is scratch state, not verified knowledge: edit it freely with write_task_note, and do NOT\n\
         copy it into store_knowledge.\n\n{note}"
    ))
}
