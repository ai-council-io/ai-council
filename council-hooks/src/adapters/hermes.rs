//! Hermes Agent's dialect: the payload of the shell hooks Hermes runs from the `hooks:` block of its
//! `config.yaml`, and the answers it acts on. Measured on Hermes 0.23.3 in a sandbox, on a fake
//! model (HK-6.4, `tests/payloads/hermes/`):
//!
//! - the event is `hook_event_name` in Hermes's own names; the turn is `extra.turn_id`; Hermes names
//!   its tools itself (`terminal`, `write_file`, `patch`, `read_file`, each with `path`);
//! - `on_session_end` comes after every turn; the session ends with `on_session_finalize`;
//! - `pre_verify` is the end of a turn only where the turn edited code, at most three times in a row;
//! - a hook's text reaches the model from `pre_llm_call` only, as `{"context": …}`, once a turn; a
//!   tool event's or the session start's text does not, so there the answer is "no channel".
//!
//! What it does not do: make a relative tool path absolute. The payload's `cwd`, and the working
//! directory the hook runs in, are Hermes's own directory, not the session's, and the hook's
//! `TERMINAL_CWD` was the home directory — nothing it is handed names where the session works. Nor
//! render a refusal or a held turn: Hermes acts on `{"decision":"block"}` on `pre_tool_call` and on
//! `pre_verify` (measured), and they arrive with the first hook that needs them (HK-3).

use serde_json::{json, Value};

use super::text_at;
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::field;

pub struct Hermes;

impl Dialect for Hermes {
    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let name = field(&payload, "hook_event_name");
        Inbound::Event(Event {
            moment: moment_of(&name),
            session_id: field(&payload, "session_id"),
            turn_id: field(&payload["extra"], "turn_id"),
            permission_mode: String::new(),
            held_before: false,
            tool: tool_of(&payload),
            cwd: String::new(),
            prompt: text_at(&payload, &["extra", "user_message"]),
            reader: Reader::default(),
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if event_name != "pre_llm_call" {
            return None;
        }
        if reply.context.is_empty() {
            return Some(String::new());
        }
        Some(format!("{}\n", json!({"context": reply.context})))
    }
}

fn moment_of(name: &str) -> Moment {
    match name {
        "on_session_start" => Moment::SessionStart,
        "pre_llm_call" => Moment::Prompt,
        "pre_tool_call" => Moment::BeforeTool,
        "post_tool_call" => Moment::AfterTool,
        "pre_verify" => Moment::TurnEnd,
        "on_session_finalize" => Moment::SessionEnd,
        _ => Moment::Other,
    }
}

fn tool_of(payload: &Value) -> Option<ToolCall> {
    let name = field(payload, "tool_name");
    if name.is_empty() {
        return None;
    }
    let input = &payload["tool_input"];
    let kind = match name.as_str() {
        "terminal" => ToolKind::Shell {
            command: field(input, "command"),
        },
        "write_file" | "patch" => ToolKind::Writes {
            paths: vec![field(input, "path")],
        },
        "read_file" => ToolKind::Reads {
            path: field(input, "path"),
        },
        _ => ToolKind::Other,
    };
    Some(ToolCall::without_result(name, kind))
}

/// The hooks of the program this agent cannot run, and why (HK invariant 11).
pub const LACKS: &[Lack] = &[("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),("install-status", Gap::Agent, "no channel from a hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),("doc-reminder", Gap::Agent, "Hermes does not hand a hook the session's working directory, so the tree whose changes the reminder is about is not known (measured on 0.23.3)"),("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("project-conventions", Gap::Agent, "Hermes does not hand a hook the session's working directory, so the project whose rules a prompt would bring is not known (measured on 0.23.3)"),
    ("completion-check", Gap::Agent, "Hermes does not hand a hook the session's working directory, so the tree whose changes the checklist is about is not known (measured on 0.23.3)"),
    ("session-marker", Gap::Agent, "this agent reaches Council's MCP server over HTTP, not through the stdio bridge (council-hooks mcp-bridge) that reads a session marker, so there is no reader to publish the session for"),
    ("cleanup-dedup", Gap::Agent, "Council registers one hook in Hermes, update-notice, because each hook Hermes is given waits for the person's approval (measured on 0.23.3), so its sessions' state is dropped only by another agent's sweep of sessions untouched for two hours, or stays in the temporary directory"),
    (
        "context", Gap::Agent,
        "only pre_llm_call's context reaches the model, once a turn (measured on 0.23.3), so a file's context cannot arrive with the call that touches it",
    ),
    (
        "recall-trigger", Gap::Agent,
        "a recollection is said beside the call that acts, the channel a file's context needs: only pre_llm_call's context reaches the model, once a turn (measured on 0.23.3), so a file's context cannot arrive with the call that touches it",
    ),
    (
        "kb-gate", Gap::Council,
        "the gate judges by the agent's own files — its transcript of knowledge calls, where it registers Council's MCP server, how the person waives the gate, its subagents' definitions — and for Hermes those readers are not built, so the KB-first gate is not registered",
    ),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("knowledge-read", Gap::Agent, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    (
        "deliver-to-agent", Gap::Agent,
        "only pre_llm_call's context reaches the model, once a turn (measured on 0.23.3), so a refusal before a call cannot hand material over",
    ),
    (
        "agent-telemetry", Gap::Agent,
        "Hermes does not hand a hook the session's working directory, so the project a session's events belong to is not known (measured on 0.23.3)",
    ),
    (
        "knowledge-tree", Gap::Agent,
        "Hermes does not hand a hook the session's working directory, so the tree the knowledge was written in is not known (measured on 0.23.3)",
    ),
    (
        "session-link", Gap::Council,
        "Hermes calls MCP tools through tool_call, and a hook payload of that call has not been recorded, so the Council tool behind it is not read",
    ),
    (
        "reanalyze", Gap::Agent,
        "Hermes does not hand a hook the session's working directory, so a written file's place in the project is not known (measured on 0.23.3)",
    ),
    (
        "finish-analysis", Gap::Agent,
        "Hermes does not hand a hook the session's working directory, so the project whose changes end the turn is not known (measured on 0.23.3)",
    ),
    (
        "knowledge-provenance", Gap::Council,
        "Hermes calls MCP tools through tool_call, and a hook payload of that call has not been recorded, so the entry a knowledge write produced is not read",
    ),
    (
        "knowledge-render-report", Gap::Agent,
        "Hermes runs a hook only after a person approves it, and Council registers one for it (update-notice); its end of a turn, pre_verify, carries none",
    ),
];
