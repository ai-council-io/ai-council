//! DeepSeek Harness's dialect: the payload Council's plugin
//! (`scripts/hooks/ai-council-conventions/dsh_plugin/ai-council.js`) builds inside the agent from its
//! Cordis events, and the answer the plugin applies. Measured on `@deepseek-ai/dsh` 0.2.2-rc.5 from npm
//! in a sandbox, `--profile headless`, on a stand-in Anthropic Messages model (HK-6.8,
//! `tests/payloads/deepseek-harness/`):
//!
//! - the plugin sends `hook_event_name` (the Cordis event), `session_id` and `cwd` (the session's
//!   header) and `event` — the event's own fields under the agent's names (`name`, `arguments`,
//!   `result`, `source`);
//! - `agent/created` opens a session (`agent/session-start` did not arrive in a headless run), and
//!   `agent/disposed` closes it; `agent/pre-step` runs before every model request of a turn, and only
//!   the first carries a message the person sent (source `user`): the others continue the turn;
//! - the tools are `bash` (`command`), `write`, `edit` and `read` (`file_path`, relative to the
//!   session's directory when the model gave it so); MCP tools are `mcp__<server>__<tool>`;
//! - a message the plugin adds to the step on `agent/pre-step` reaches the model and stays in the
//!   history; so does one added after a tool's answer on `tools/post-execute`. Nothing reaches the
//!   model before a call but a refusal's reason, and `agent/turn-stopping` can keep the turn going.
//!
//! What it does not do: read a turn id — no event names one. Nor render a refusal or a held turn: no
//! hook that refuses or holds is registered for this agent (`LACKS`).

use serde_json::{json, Value};

use super::absolute;
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::field;
use crate::process::ClientProcess;

pub struct Dsh;

/// DeepSeek Harness from npm is the script `…/.bin/dsh` Node runs (its main thread is `MainThread` in the
/// process table), which starts both the hook program and Council's bridge — its MCP client is a plugin
/// in the same process (measured on 0.2.2-rc.5 headless, HK-7.43).
const CLIENT: ClientProcess = ClientProcess {
    names: &["dsh"],
    pid_var: None,
    session_var: None,
    script: true,
    helper_runs_hooks: false,
};

impl Dialect for Dsh {
    fn client(&self) -> Option<ClientProcess> {
        Some(CLIENT)
    }

    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let name = field(&payload, "hook_event_name");
        let moment = moment_of(&name, &payload["event"]);
        let prompt = (moment == Moment::Prompt).then(|| field(&payload["event"], "prompt"));
        Inbound::Event(Event {
            moment,
            session_id: field(&payload, "session_id"),
            turn_id: String::new(),
            permission_mode: String::new(),
            held_before: false,
            tool: tool_of(&payload),
            cwd: field(&payload, "cwd"),
            prompt,
            reader: Reader {
                call_id: field(&payload["event"], "callId"),
                ..Reader::default()
            },
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if !matches!(event_name, "agent/pre-step" | "tools/post-execute") {
            return None;
        }
        if reply.context.is_empty() {
            return Some(String::new());
        }
        Some(format!("{}\n", json!({ "context": reply.context })))
    }
}

fn moment_of(name: &str, event: &Value) -> Moment {
    match name {
        "agent/created" => Moment::SessionStart,
        "agent/pre-step" if from_the_person(event) => Moment::Prompt,
        "agent/pre-step" => Moment::Continuation,
        "tools/pre-execute" => Moment::BeforeTool,
        "tools/post-execute" => Moment::AfterTool,
        "agent/turn-stopping" => Moment::TurnEnd,
        "agent/disposed" => Moment::SessionEnd,
        _ => Moment::Other,
    }
}

/// A step that brings in a message the person sent, not one a tool, a plugin or the agent added.
fn from_the_person(event: &Value) -> bool {
    event["sources"]
        .as_array()
        .is_some_and(|sources| sources.iter().any(|source| source == "user"))
}

fn tool_of(payload: &Value) -> Option<ToolCall> {
    let event = &payload["event"];
    let name = field(event, "name");
    if name.is_empty() {
        return None;
    }
    let (cwd, input) = (field(payload, "cwd"), &event["arguments"]);
    let path = || absolute(&cwd, &field(input, "file_path"));
    let kind = match name.as_str() {
        "bash" => ToolKind::Shell {
            command: field(input, "command"),
        },
        "write" | "edit" => ToolKind::Writes {
            paths: vec![path()],
        },
        "read" => ToolKind::Reads { path: path() },
        _ => ToolKind::Other,
    };
    Some(ToolCall {
        result: field(event, "result"),
        input: input.clone(),
        name,
        kind,
    })
}

/// What the program cannot do for DeepSeek Harness (HK invariant 11).
pub const LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("install-status", Gap::Agent, "no channel from a hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("completion-check", Gap::Council, "DeepSeek Harness keeps a turn going with text a plugin steers in on agent/turn-stopping (measured on 0.2.2-rc.5), but how much of that text reaches the model is not measured yet, so the checklist is not handed over"),
    ("project-conventions", Gap::Council, "a message added on agent/pre-step reaches the model and stays in the history (measured on 0.2.2-rc.5), but the rules are handed once per context window, and the window ends at a compaction the program reads from the agent's record of the session — the program has no reader for DeepSeek Harness's session log, so no rules arrive with a prompt"),
    ("deliver-to-agent", Gap::Council, "a refusal's reason reaches DeepSeek Harness's model (measured on 0.2.2-rc.5), but a hand-over is booked as delivered only when the agent's own record of the session confirms it, and the program has no reader for its session log, so nothing is handed over through a refusal"),
    ("context", Gap::Council, "DeepSeek Harness carries text only after a tool's answer, not before the call (measured on 0.2.2-rc.5), and a file's context is handed once per context window, which ends at a compaction the program reads from the agent's record of the session — it has no reader for this agent's session log, so the file's context is not registered"),
    ("recall-trigger", Gap::Council, "a recollection is counted from the agent's own words in its record of the session, and the program has no reader for DeepSeek Harness's session log, so no recollection is offered"),
    ("knowledge-read", Gap::Council, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    ("kb-gate", Gap::Council, "the gate judges by the agent's own files — its record of knowledge calls, where it registers Council's MCP server, how the person waives the gate — and for DeepSeek Harness those readers are not built, so the KB-first gate is not registered"),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
];
