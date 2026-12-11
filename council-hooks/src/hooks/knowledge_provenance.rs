//! `knowledge-provenance` (after a knowledge write, fire-and-forget): record on the entry the
//! files its writing session touched since that session's previous write — `provenance_basis`
//! `session_window` (`knowledge/decision/b35cb2fa83c84535bdf2c44ab5a4c8c6`), as
//! `knowledge-provenance.sh` did. The window starts at the time kept in the session's
//! `last-knowledge-store`, which is moved to now BEFORE anything is asked, so a failed request never
//! lets the next entry inherit this one's window. A detached copy —
//! `council-hooks --agent <id> knowledge-provenance --send <session> <project> <fqn> <query>` —
//! asks `/api/v1/telemetry/sessions/<session>/cited-files?<query>` and POSTs what it names to the
//! entry's `/provenance` with `only_if_absent`, so a citation the writer gave wins; the side log
//! `ai-council-provenance-hook.log` keeps an empty window and Council's answer.
//!
//! The writes are `store_knowledge`, `update_knowledge`, `merge_knowledge` and
//! `store_knowledge_files`, as the bash hook's matcher named them; the text cited is the first one the
//! answer names — the tag's `revision=` when the write was recorded as a revision of the writer's
//! branch (ADR-233), so the files land on that text and not on the entry's head, else its `fqn=`.
//!
//! What it does not do: cite files for a writer who named `cited_files` itself, or for a write whose
//! answer names no entry; know files the session's telemetry did not file — the files
//! are the telemetry's, under the session id this hook is handed.

use std::env;
use std::fs;
use std::path::PathBuf;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::detach;
use crate::env::Env;
use crate::event::{Event, Inbound, ToolCall};
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::log::HookLog;
use crate::places::Places;
use crate::project;
use crate::state;

const NAME: &str = "knowledge-provenance";
/// The side log's name, as the bash hook named it.
const SIDE_LOG: &str = "provenance";
const ALLOWANCE: Duration = Duration::from_secs(5);
/// Each of the copy's two questions, as the bash hook's `curl --max-time 8`.
const SEND_FOR: Duration = Duration::from_secs(8);

pub fn run(hook: &Hook, args: &[String]) -> i32 {
    if args.first().map(String::as_str) == Some("--send") {
        return send(hook.env, &args[1..]);
    }
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => {
            log.input(&payload);
            hand_off(hook, &log, &event);
        }
        Inbound::Empty => log.step("no payload"),
    }
    log.end(0);
    0
}

fn hand_off(hook: &Hook, log: &HookLog, event: &Event) {
    let Some(fqn) = entry_of(event, log) else {
        return;
    };
    let program = env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let config = Config::load(hook.env, &config::file_beside(&program));
    let dir = project::hook_dir(hook.env, &event.cwd);
    let Some(project) = project::find(hook.env, &config, log, &dir, ALLOWANCE) else {
        return log.step("project not resolved, cannot attach provenance");
    };
    if !may_ask(&config, event, log) {
        return;
    }
    let Some(query) = window(hook.env, event, &fqn, log) else {
        return;
    };
    let args = [
        "--agent",
        &hook.agent.id,
        NAME,
        "--send",
        &event.session_id,
        &project.id,
        &fqn,
        &query,
    ];
    if let Err(error) = detach::spawn(&program, &args) {
        log.step(&format!("the provenance could not be started: {error}"));
    }
}

/// A key to ask with and a session to ask about — or why there is none.
fn may_ask(config: &Config, event: &Event, log: &HookLog) -> bool {
    if config.token.is_none() {
        log.step("no auth token, skipping provenance");
        return false;
    }
    if event.session_id.is_empty() {
        log.step("no session id, cannot ask which files were touched");
        return false;
    }
    true
}

/// The entry a knowledge write names, when its writer named no files of its own.
fn entry_of(event: &Event, log: &HookLog) -> Option<String> {
    let Some(stored) = event.tool.as_ref().filter(|tool| is_cited_write(tool)) else {
        log.step("not a knowledge write provenance is recorded for");
        return None;
    };
    let fqn = crate::hooks::knowledge_tree::first_text(&stored.result);
    if fqn.is_none() {
        log.step("no fqn in tool_response, nothing to attach provenance to");
        return None;
    }
    let named = named_count(&stored.input["cited_files"]);
    if named != 0 {
        log.step(&format!(
            "cited_files passed explicitly ({named}), leaving provenance alone"
        ));
        return None;
    }
    fqn
}

fn is_cited_write(tool: &ToolCall) -> bool {
    const WRITES: [&str; 4] = [
        "store_knowledge",
        "update_knowledge",
        "merge_knowledge",
        "store_knowledge_files",
    ];
    crate::council_tools::bare(&tool.name).is_some_and(|name| WRITES.contains(&name))
}

/// How many files the writer named itself: a list's length; one for any other value but "".
fn named_count(cited: &Value) -> usize {
    match cited {
        Value::Null => 0,
        Value::Array(files) => files.len(),
        Value::String(text) if text.is_empty() => 0,
        _ => 1,
    }
}

/// The query of this write's window — `since=<previous write>&before=<now>`, or `before=<now>` for
/// the session's first — with the session's marker moved to now first.
fn window(env: &Env, event: &Event, fqn: &str, log: &HookLog) -> Option<String> {
    let root = Places::resolve(env).state_root;
    let Ok(dir) = state::ensure_session_dir(&root, &event.session_id) else {
        log.step("the session directory could not be made");
        return None;
    };
    let marker = dir.join("last-knowledge-store");
    let since = fs::read_to_string(&marker).unwrap_or_default();
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs());
    let _ = fs::write(&marker, now.to_string());
    let opened = if since.is_empty() {
        "session-start"
    } else {
        &since
    };
    log.step(&format!(
        "attaching provenance to {fqn} (session={} window={opened}..{now})",
        event.session_id
    ));
    Some(if since.is_empty() {
        format!("before={now}")
    } else {
        format!("since={since}&before={now}")
    })
}

/// `%`, `/`, `:` and space percent-encoded, as the bash hook's `sed` did — the fqn as one path segment.
fn encoded(fqn: &str) -> String {
    fqn.replace('%', "%25")
        .replace('/', "%2F")
        .replace(':', "%3A")
        .replace(' ', "%20")
}

/// The detached copy: the window's files, then the entry's provenance; what came of it in the side log.
fn send(env: &Env, args: &[String]) -> i32 {
    let [session, project, fqn, query] = args else {
        return 2;
    };
    let program = env::current_exe().unwrap_or_default();
    let config = Config::load(env, &config::file_beside(&program));
    let http = Http::new(&config).patient();
    let files = cited_files(&http, &config, session, query);
    if files.is_empty() {
        crate::side_log::append(env, SIDE_LOG, &format!("no files in window for {fqn}"));
        return 0;
    }
    let url = format!(
        "{}/api/v1/projects/{project}/knowledge/{}/provenance",
        config.api_url,
        encoded(fqn)
    );
    let body = json!({"cited_files": files, "only_if_absent": true, "basis": "session_window"});
    let line = match http.post_json_within(&url, &body.to_string(), &Budget::unbounded(), SEND_FOR)
    {
        Ok(answer) if (200..300).contains(&answer.status) => answer.body,
        Ok(answer) => format!("provenance for {fqn} not recorded: http={}", answer.status),
        Err(_) => format!("provenance for {fqn} not recorded: http=000"),
    };
    if !line.is_empty() {
        crate::side_log::append(env, SIDE_LOG, &line);
    }
    0
}

/// The files Council's telemetry names for the window; none when it cannot be asked or names none.
fn cited_files(http: &Http, config: &Config, session: &str, query: &str) -> Vec<Value> {
    let url = format!(
        "{}/api/v1/telemetry/sessions/{session}/cited-files?{query}",
        config.api_url
    );
    let Ok(answer) = http.get_within(&url, &Budget::unbounded(), SEND_FOR) else {
        return Vec::new();
    };
    if !(200..300).contains(&answer.status) {
        return Vec::new();
    }
    let doc: Value = serde_json::from_str(&answer.body).unwrap_or(Value::Null);
    doc["cited_files"].as_array().cloned().unwrap_or_default()
}
