//! `session-link` (after a knowledge tool, fire-and-forget): tell Council that this client session
//! observed the call, so the session and its MCP transport session can be tied by co-observation
//! (`ai_council_telemetry.session_link.decide_link`, ADR-090; the reasons in its knowledge entries).
//!
//! The hook reads the session and the tool's own name (`council_tools::bare`), and hands the report to
//! a detached copy of itself: `council-hooks --agent <id> session-link --send <session> <tool>` POSTs
//! `{"client_session_id", "tool_name"}` to `/api/v1/telemetry/session-link`. A refusal is a normal
//! answer, logged by the server; only a failure is written to the side log
//! `ai-council-session-link-hook.log`.
//!
//! What it does not do: decide the link — Council does, and refuses when two MCP sessions called the
//! tool inside the window; report a tool that hands no knowledge over; wait for the answer.

use std::env;
use std::path::PathBuf;
use std::time::Duration;

use serde_json::json;

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::detach;
use crate::env::Env;
use crate::event::{Event, Inbound};
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::log::HookLog;

const NAME: &str = "session-link";
/// The tools that hand knowledge over, and the write: the calls a session observes.
const LINKED: [&str; 6] = [
    "list_knowledge",
    "get_knowledge",
    "brief_me_on",
    "list_conventions",
    "ask_question",
    "store_knowledge",
];
/// The detached copy's one question, as the bash hook's `curl --max-time 8`.
const SEND_FOR: Duration = Duration::from_secs(8);

/// The tool's own name when `name` is one of the knowledge tools a session link is reported for.
pub fn linked_tool(name: &str) -> Option<&str> {
    crate::council_tools::bare(name).filter(|tool| LINKED.contains(tool))
}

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
    let tool = event.tool.as_ref().and_then(|tool| linked_tool(&tool.name));
    let (Some(tool), false) = (tool, event.session_id.is_empty()) else {
        return log.step("no session id or knowledge tool in payload");
    };
    let program = env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    if Config::load(hook.env, &config::file_beside(&program))
        .token
        .is_none()
    {
        return log.step("no auth token, skipping session link");
    }
    let args = [
        "--agent",
        &hook.agent.id,
        NAME,
        "--send",
        &event.session_id,
        tool,
    ];
    match detach::spawn(&program, &args) {
        Ok(_) => log.step(&format!("reported co-observation of {tool}")),
        Err(error) => log.step(&format!("the report could not be started: {error}")),
    }
}

/// The detached copy: one POST; a failure, and only a failure, goes to the side log.
fn send(env: &Env, args: &[String]) -> i32 {
    let [session, tool] = args else {
        return 2;
    };
    let program = env::current_exe().unwrap_or_default();
    let config = Config::load(env, &config::file_beside(&program));
    let url = format!("{}/api/v1/telemetry/session-link", config.api_url);
    let body = json!({"client_session_id": session, "tool_name": tool}).to_string();
    let answer =
        Http::new(&config)
            .patient()
            .post_json_within(&url, &body, &Budget::unbounded(), SEND_FOR);
    let status = answer.map_or(0, |answer| answer.status);
    if !(200..300).contains(&status) {
        crate::side_log::append(
            env,
            NAME,
            &format!("{tool} for {session}: http={status:03}"),
        );
    }
    0
}
