//! The `openclaw` dialect: the payload Council's plugin for OpenClaw
//! (`scripts/hooks/ai-council-conventions/openclaw_plugin/index.js`) builds from OpenClaw's typed plugin
//! hooks, and the answer the plugin hands back. Measured on OpenClaw 2026.12.1 in a sandbox, on a fake
//! model (HK-7.35 part 12, `tests/payloads/openclaw/`):
//!
//! - the plugin sends `hook_event_name` (`before_prompt_build`, `before_tool_call`, `after_tool_call`,
//!   `before_agent_finalize`), `session_id` (OpenClaw's `ctx.sessionId`), `cwd` (the agent's
//!   workspace, where its tools act — OpenClaw names it to the turn hooks only, and the plugin keeps it
//!   for the tool hooks) and `event` — OpenClaw's own: `prompt`, a tool's `toolName`, `params` and, after
//!   it ran, `result`;
//! - `before_prompt_build` takes `{prependContext}`, set before the person's message and kept for every
//!   call of the model in the turn;
//! - a tool of an MCP server reaches the model deferred and is called through `dispatch_action`;
//!   OpenClaw fires the tool hooks twice for it — for `dispatch_action` and for the server's tool by its
//!   own name (`ai-council__update_knowledge`, `result.details.mcpServer`) — so the second is the call,
//!   and `dispatch_action` is read as a tool Council does not know.
//!
//! What it does not do: hold the end of a turn — OpenClaw does not rerun a turn that had side effects
//! when `before_agent_finalize` asks for a revision (measured: "requested revision after potential side
//! effects; not rewinding"), and a turn the checklist is for has them; or render a refusal
//! (`before_tool_call`'s `block`), which arrives with the first hook that needs it.

use serde_json::{json, Value};

use super::absolute;
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::{answer_text, field};
use crate::process::ClientProcess;

pub struct Openclaw;

/// OpenClaw's process titles itself `openclaw` (its executable is `node`) and starts the hook program; it
/// starts Council's bridge from its supervisor's anchor process (`node …/service-child-group-anchor.js`), a
/// child of it running the same program, which the bridge reads past (`process::kin`). OpenClaw has no
/// session start, so the marker is written before each prompt is built (measured on 2026.12.1, HK-7.43).
const CLIENT: ClientProcess = ClientProcess {
    names: &["openclaw"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

impl Dialect for Openclaw {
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
            "before_tool_call" | "after_tool_call" => tool_of(&payload),
            _ => None,
        };
        let prompt = payload["event"]["prompt"].as_str().map(str::to_owned);
        Inbound::Event(Event {
            moment: moment_of(&name),
            session_id: field(&payload, "session_id"),
            turn_id: String::new(),
            permission_mode: String::new(),
            held_before: false,
            tool,
            cwd: field(&payload, "cwd"),
            prompt: prompt.filter(|_| name == "before_prompt_build"),
            reader: Reader::default(),
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if event_name != "before_prompt_build" {
            return None;
        }
        if reply.context.is_empty() {
            return Some(String::new());
        }
        Some(format!("{}\n", json!({ "prependContext": reply.context })))
    }
}

fn moment_of(name: &str) -> Moment {
    match name {
        "before_prompt_build" => Moment::Prompt,
        "before_tool_call" => Moment::BeforeTool,
        "after_tool_call" => Moment::AfterTool,
        "before_agent_finalize" => Moment::TurnEnd,
        _ => Moment::Other,
    }
}

/// The call a tool hook is about: OpenClaw's tool by its name, with its parameters and its answer.
fn tool_of(payload: &Value) -> Option<ToolCall> {
    let event = &payload["event"];
    let (name, input) = (field(event, "toolName"), event["params"].clone());
    if name.is_empty() {
        return None;
    }
    Some(ToolCall {
        kind: kind_of(&name, &input, &field(payload, "cwd")),
        name,
        result: answer_text(&event["result"]["content"]),
        input,
    })
}

/// What the call does: `exec`'s command, the file `write` or `edit` changes, the file `read` reads.
fn kind_of(name: &str, input: &Value, cwd: &str) -> ToolKind {
    match name {
        "exec" => ToolKind::Shell {
            command: field(input, "command"),
        },
        "write" | "edit" => ToolKind::Writes {
            paths: vec![absolute(cwd, &field(input, "path"))],
        },
        "read" => ToolKind::Reads {
            path: absolute(cwd, &field(input, "path")),
        },
        _ => ToolKind::Other,
    }
}

/// The hooks of the program OpenClaw cannot run, and why (HK invariant 11).
pub const LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("install-status", Gap::Agent, "no channel from a plugin hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),
    (
        "completion-check", Gap::Agent,
        "OpenClaw reruns a turn for before_agent_finalize's revision only when the turn had no side effects (measured on 2026.12.1: \"requested revision after potential side effects; not rewinding\"), and the checklist is for turns that changed something",
    ),
    (
        "context", Gap::Agent,
        "OpenClaw's before_tool_call can only block a call, change its parameters or ask for approval (its plugin hook reference), so a file's context cannot arrive beside the call that touches it",
    ),
    (
        "recall-trigger", Gap::Agent,
        "a recollection is said beside the call that acts, and OpenClaw's before_tool_call carries no text beside a call",
    ),
    ("knowledge-read", Gap::Agent, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    (
        "kb-gate", Gap::Council,
        "the gate judges by the agent's own record of knowledge calls and its MCP registration, and for OpenClaw those readers are not built, so the KB-first gate is not registered",
    ),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    (
        "deliver-to-agent", Gap::Council,
        "the rulebook and queued material are handed over by refusing a call, and the refusal is built with the KB-first gate's readers, which are not built for OpenClaw (kb-gate)",
    ),
    (
        "agent-telemetry:session-start", Gap::Agent,
        "OpenClaw's one-shot run (openclaw agent --local) fires no session_start (measured on 2026.12.1), so Council registers nothing on it and a session's start is not recorded",
    ),
    (
        "agent-telemetry:session-end", Gap::Agent,
        "OpenClaw's one-shot run fires no session_end (measured on 2026.12.1), so a session's end is not recorded",
    ),
    (
        "cleanup-dedup", Gap::Agent,
        "OpenClaw's one-shot run fires neither session_start nor session_end (measured on 2026.12.1), so its sessions' state is dropped only by the sweep of sessions untouched for two hours",
    ),
];
