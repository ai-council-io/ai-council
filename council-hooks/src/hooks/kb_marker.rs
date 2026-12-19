//! A Council answer ends the refusal run in the current window.
//! Only a knowledge read can open a place or set the window's consultation marker.
//! The hook relies on the client's after-tool event and ignores errors marked in the answer.

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::Value;
use std::time::{Duration, Instant};

use super::kb_gate::KB_TOOLS;
use super::kb_gate_place::{marker, territory_of};
use super::kb_gate_refuse;
use crate::budget::Budget;
use crate::config::{self, Config};
use crate::event::{Event, Inbound, Moment};
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::log::HookLog;
use crate::places::Places;
use crate::project::{self, Project};
use crate::{council_tools, tool_answer, window};

const NAME: &str = "kb-marker";
/// `hook_budget 4`, 1 s under the 5 s the registration gives it.
pub(crate) const BUDGET: Duration = Duration::from_secs(4);

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => {
            log.input(&payload);
            mark(hook, &log, &event);
        }
        Inbound::Empty => log.step("no payload — nothing to mark"),
    }
    log.end(0);
    0
}

fn mark(hook: &Hook, log: &HookLog, event: &Event) {
    if event.session_id.is_empty() {
        return log.step("no session_id — nothing to mark");
    }
    if hook.gate().is_none() {
        return log.step("the KB-first gate does not run in this agent — nothing to mark");
    }
    let Some(tool) = event.tool.as_ref() else {
        return;
    };
    let Some(name) = council_tools::bare(&tool.name) else {
        return;
    };
    if event.moment != Moment::AfterTool || failed_answer(&tool.result) {
        return;
    }
    let root = Places::resolve(hook.env).state_root;
    let project_dir = project::hook_dir(hook.env, &event.cwd);
    let Some(project) = resolved(hook, log, &root, &project_dir) else {
        return log.step("no project_id — nothing to mark");
    };
    let Some(window) = current_window(hook, event, &root) else {
        return log.step("the agent's window could not be made — nothing to mark");
    };
    let id = &project.id;
    kb_gate_refuse::reset(&window, id);
    if KB_TOOLS.contains(&name) {
        open_briefed_place(log, event, &window, id, &project_dir);
        open_pending_territory(log, &window.join(format!("kb-pending-{id}")), &window, id);
        open_window(log, &window, id);
    }
}

fn failed_answer(answer: &str) -> bool {
    if serde_json::from_str::<Value>(answer)
        .is_ok_and(|value| value["isError"] == true || value["is_error"] == true)
    {
        return true;
    }
    tool_answer::text_of(answer)
        .trim_start()
        .starts_with("Error executing tool ")
}

fn current_window(hook: &Hook, event: &Event, root: &Path) -> Option<PathBuf> {
    let (session, agent) = (&event.session_id, &event.reader.agent_id);
    let transcript = window::agent_transcript(&event.reader.transcript, agent);
    let own = window::Transcript {
        path: &transcript,
        mark: hook.compaction(),
    };
    window::window_dir(root, session, agent, own)
}

/// The whole window, for a gate run that could name no territory.
fn open_window(log: &HookLog, window: &Path, id: &str) {
    let whole = marker(window, id, "");
    touch(&whole);
    log.step(&format!("KB marker set: {}", whole.display()));
}

/// The territory the gate refused and left behind: refused → asked → open.
fn open_pending_territory(log: &HookLog, pending: &Path, window: &Path, id: &str) {
    if !pending.is_file() {
        return;
    }
    let territory = fs::read_to_string(pending).unwrap_or_default();
    let territory = territory.trim_end_matches('\n');
    if !territory.is_empty() {
        touch(&marker(window, id, territory));
        log.step(&format!("KB marker set for territory: {territory}"));
    }
    let _ = fs::remove_file(pending);
}

/// The place a brief resolved its target to, when this checkout holds it.
fn open_briefed_place(log: &HookLog, event: &Event, window: &Path, id: &str, project_dir: &Path) {
    let Some(tool) = event.tool.as_ref() else {
        return;
    };
    if council_tools::bare(&tool.name) != Some("brief_me_on") {
        return;
    }
    let stored = tool_answer::brief_file(&tool_answer::text_of(&tool.result));
    let place = tool_answer::checkout_path(&stored, project_dir);
    let territory = territory_of(&place);
    if territory.is_empty() || !project_dir.join(&territory).exists() {
        return;
    }
    touch(&marker(window, id, &territory));
    log.step(&format!(
        "KB marker set for the place the brief resolved to: {territory} ({place})"
    ));
}

fn resolved(hook: &Hook, log: &HookLog, root: &Path, project_dir: &Path) -> Option<Project> {
    let program = std::env::current_exe().unwrap_or_default();
    let config = Config::load(hook.env, &config::file_beside(&program));
    let http = Http::new(&config);
    let budget = Budget::from_start(Instant::now(), BUDGET, hook.env);
    let ask = project::Ask {
        env: hook.env,
        config: &config,
        state_root: root,
        http: &http,
        budget: &budget,
        log,
    };
    project::resolve(&ask, project_dir)
}

/// `touch`: the file made, or its modification time moved to now.
fn touch(file: &Path) {
    if let Some(parent) = file.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(opened) = fs::OpenOptions::new().create(true).append(true).open(file) {
        let _ = opened.set_modified(std::time::SystemTime::now());
    }
}
