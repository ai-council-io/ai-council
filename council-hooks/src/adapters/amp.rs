//! The `amp` dialect: the payload Council's plugin for Amp
//! (`scripts/hooks/ai-council-conventions/amp_plugin/ai-council.js`) builds from Amp's plugin events, and
//! the answer the plugin hands back to Amp. Built from Amp's plugin types (`@ampcode/plugin`), its plugin
//! documentation and the code of its plugin runtime (Amp CLI 0.0.1796227245) — no Amp turn runs without
//! an Amp account, so none of it is seen in a turn (HK-D24, `tests/payloads/amp/`):
//!
//! - the plugin sends `hook_event_name` (`session.start`, `agent.start`, `tool.call`, `tool.result`,
//!   `agent.end`), `session_id` (the thread's id), `cwd` (the workspace root) and `event` — Amp's own
//!   fields, and on a tool event what Amp's helpers say the call does: `shell` (`{command, dir}`) and
//!   `files` (the paths it changes);
//! - `agent.start` takes `{message: {content, display}}`, appended to the person's prompt and hidden;
//!   `agent.end` takes `{action: "continue", userMessage}`, a new turn the plugin starts, which opens
//!   with that message — so a turn opening with Council's hold mark is the one a hold started.
//!
//! What it does not do: read a tool that runs on Amp's servers (`Task`, `skill`, MCP servers connected in
//! Amp's settings) — Amp fires no event for those; or render a refusal (`tool.call`'s
//! `reject-and-continue`), which arrives with the first hook that needs it.

use serde_json::{json, Value};

use super::absolute;
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::{answer_text, field};
use crate::process::ClientProcess;

pub struct Amp;

/// The first line of every message a hold continues a thread with; the turn it starts is read as one
/// that follows a hold.
const HOLD_MARK: &str = "[AI Council: the end of the turn was held]";

/// Amp's main process (`amp`) starts Council's MCP bridge, and runs its plugins — Council's among them,
/// which start the hooks — in a helper of its own program, `amp run /tmp/amp-plugin-runtime-*/plugin-runtime.ts`
/// (measured on 0.0.1796227245, HK-7.43): the session is published under the main process. The session
/// is the payload's, the thread's id.
const CLIENT: ClientProcess = ClientProcess {
    names: &["amp"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: true,
};

impl Dialect for Amp {
    fn client(&self) -> Option<ClientProcess> {
        Some(CLIENT)
    }

    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let name = field(&payload, "hook_event_name");
        let tool = match name.as_str() {
            "tool.call" | "tool.result" => tool_of(&payload),
            _ => None,
        };
        let message = payload["event"]["message"].as_str().map(str::to_owned);
        Inbound::Event(Event {
            moment: moment_of(&name),
            session_id: field(&payload, "session_id"),
            turn_id: String::new(),
            permission_mode: String::new(),
            held_before: name == "agent.end"
                && message.as_deref().is_some_and(|m| m.starts_with(HOLD_MARK)),
            tool,
            cwd: field(&payload, "cwd"),
            prompt: message.filter(|_| name == "agent.start"),
            reader: Reader::default(),
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        let answer = match event_name {
            "agent.start" if !reply.context.is_empty() => {
                json!({"message": {"content": reply.context, "display": false}})
            }
            "agent.end" => match &reply.hold {
                Some(reason) => {
                    json!({"action": "continue", "userMessage": format!("{HOLD_MARK}\n{reason}")})
                }
                None => return Some(String::new()),
            },
            "agent.start" => return Some(String::new()),
            _ => return None,
        };
        Some(format!("{answer}\n"))
    }
}

fn moment_of(name: &str) -> Moment {
    match name {
        "session.start" => Moment::SessionStart,
        "agent.start" => Moment::Prompt,
        "tool.call" => Moment::BeforeTool,
        "tool.result" => Moment::AfterTool,
        "agent.end" => Moment::TurnEnd,
        _ => Moment::Other,
    }
}

/// The call a tool event is about, read for what Amp's helpers say it does; `Read` names its path.
fn tool_of(payload: &Value) -> Option<ToolCall> {
    let event = &payload["event"];
    let name = field(event, "tool");
    if name.is_empty() {
        return None;
    }
    Some(ToolCall {
        kind: kind_of(&name, event, &field(payload, "cwd")),
        name,
        result: answer_text(&event["output"]),
        input: event["input"].clone(),
    })
}

/// What the call does: the shell command or the changed files Amp's helpers named, else `Read`'s path.
fn kind_of(name: &str, event: &Value, cwd: &str) -> ToolKind {
    let command = field(&event["shell"], "command");
    if !command.is_empty() {
        return ToolKind::Shell { command };
    }
    let files: Vec<String> = event["files"]
        .as_array()
        .map(|all| {
            all.iter()
                .filter_map(Value::as_str)
                .map(|p| absolute(cwd, p))
                .collect()
        })
        .unwrap_or_default();
    match name {
        _ if !files.is_empty() => ToolKind::Writes { paths: files },
        "Read" => ToolKind::Reads {
            path: absolute(cwd, &field(&event["input"], "path")),
        },
        _ => ToolKind::Other,
    }
}

/// Why Amp's hooks are named "not checked live" (HK-D24).
pub const UNVERIFIED: &str = "Council's hooks for Amp are built from Amp's plugin types, documentation and plugin runtime \
(Amp CLI 0.0.1796227245, read 2026-12-02) and no Amp turn has run them yet: Amp runs no turn before its sign-in, \
and Council has no Amp account to sign in with";

/// The hooks of the program Amp cannot run, and why (HK invariant 11).
pub const LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("install-status", Gap::Council, "Amp's plugin API has a line to the person (ctx.ui.notify), and Council has not built its hook on it; the same problems reach the person in Council, Profile → My computers"),
    (
        "context", Gap::Agent,
        "Amp's tool.call answers only allow, reject, modify or synthesize (its plugin types), so a file's context cannot arrive beside the call that touches it",
    ),
    (
        "recall-trigger", Gap::Agent,
        "a recollection is said beside the call that acts, and Amp's tool.call carries no text beside a call (its plugin types)",
    ),
    ("knowledge-read", Gap::Agent, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    (
        "kb-gate", Gap::Council,
        "the gate judges by the agent's own record of knowledge calls and its MCP registration, and for Amp those readers are not built (its threads live on Amp's servers), so the KB-first gate is not registered",
    ),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    (
        "deliver-to-agent", Gap::Council,
        "the rulebook and queued material are handed over by refusing a call, and the refusal is built with the KB-first gate's readers, which are not built for Amp (kb-gate)",
    ),
    (
        "agent-telemetry:session-end", Gap::Agent,
        "Amp hands a plugin no end of a thread (its documentation: there is no session.end event), so a session's end is not recorded",
    ),
    (
        "cleanup-dedup:session-end", Gap::Agent,
        "Amp hands a plugin no end of a thread, so its sessions' state is dropped only by the sweep of sessions untouched for two hours",
    ),
];
