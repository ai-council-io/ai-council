//! Cursor's dialect: the payload of the hooks Cursor runs from `~/.cursor/hooks.json`, and the
//! answers it acts on. NOT measured: no Cursor session has run these hooks, because Cursor runs no
//! hook before its sign-in and takes no fake model (HK-6.5), and there is no account to sign in with
//! (HK-D14). Everything here is read off Cursor's documentation (cursor.com/docs/hooks, read
//! 2026-11-25); the fixtures in `tests/payloads/cursor/` are written from it, not recorded:
//!
//! - the event is `hook_event_name` in camelCase; the session is `conversation_id` and the turn
//!   `generation_id`, both in every event; `cwd` comes with the tool events only, so elsewhere the
//!   session's directory is the first of `workspace_roots`;
//! - `postToolUse` carries `additional_context` to the conversation — the one channel to the model a
//!   hook is awaited on; `sessionStart` is not awaited and `beforeSubmitPrompt` adds no text;
//! - a file edit is `afterFileEdit` with an absolute `file_path`; a read is named only before it, by
//!   `beforeReadFile`; a shell call is the `Shell` tool with `tool_input.command`; an MCP call is
//!   `afterMCPExecution`, with the server's key in `mcp.json` (`mcp_server_name`) beside the tool, its
//!   arguments and its result as JSON text;
//! - `stop` ends a turn when its `status` is `completed`; a held turn is `followup_message`, which
//!   Cursor submits as the next user message. The documentation names no limit on its length (read
//!   2026-11-27), so the adapter declares no channels and the completion checklist is held whole.
//!
//! What it does not do: render a refusal (`permission: deny` with `agent_message`) — no hook that
//! refuses is registered for Cursor; nor read
//! a file a `postToolUse` writes or reads, whose `tool_input` the documentation does not show: edits
//! come from `afterFileEdit` alone, so none is counted twice. A payload it does not know is an event
//! of no moment, and a hook says nothing on it (HK-D14).

use serde_json::{json, Value};

use super::{absolute, text_at};
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::{answer_text, field};
use crate::process::ClientProcess;

pub struct Cursor;

/// Cursor CLI's launcher runs `exec -a "$0" node … <versions folder>/index.js`: the process table names
/// the process `MainThread` and its executable cannot be read, so the path of the script — under
/// `~/.local/share/cursor-agent/versions/<v>/`, where Cursor's official installer puts it — names it
/// (measured on 2026.12.02 as the parent of Council's bridge, HK-7.43). Which process starts the hooks
/// is from Cursor's documentation (HK-D14): it runs none before a sign-in. The session is the payload's
/// `conversation_id`.
const CLIENT: ClientProcess = ClientProcess {
    names: &["cursor-agent"],
    pid_var: None,
    session_var: None,
    script: true,
    helper_runs_hooks: false,
};

impl Dialect for Cursor {
    fn client(&self) -> Option<ClientProcess> {
        Some(CLIENT)
    }

    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let name = field(&payload, "hook_event_name");
        let cwd = cwd_of(&payload);
        Inbound::Event(Event {
            moment: moment_of(&name, &payload),
            session_id: field(&payload, "conversation_id"),
            turn_id: field(&payload, "generation_id"),
            permission_mode: String::new(),
            held_before: payload["loop_count"].as_u64().is_some_and(|n| n > 0),
            tool: tool_of(&name, &payload, &cwd),
            prompt: (name == "beforeSubmitPrompt")
                .then(|| text_at(&payload, &["prompt"]))
                .flatten(),
            reader: Reader {
                call_id: field(&payload, "tool_use_id"),
                transcript: field(&payload, "transcript_path"),
                ..Reader::default()
            },
            cwd,
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if event_name == "stop" {
            let reason = reply.hold.as_deref()?;
            return Some(format!("{}\n", json!({ "followup_message": reason })));
        }
        if event_name != "postToolUse" {
            return None;
        }
        if reply.context.is_empty() {
            return Some(String::new());
        }
        Some(format!(
            "{}\n",
            json!({ "additional_context": reply.context })
        ))
    }
}

/// The session's directory: the tool event's own `cwd`, else the first workspace root.
fn cwd_of(payload: &Value) -> String {
    let cwd = field(payload, "cwd");
    if !cwd.is_empty() {
        return cwd;
    }
    payload["workspace_roots"][0]
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

fn moment_of(name: &str, payload: &Value) -> Moment {
    match name {
        "sessionStart" => Moment::SessionStart,
        "beforeSubmitPrompt" => Moment::Prompt,
        "preToolUse" | "beforeReadFile" => Moment::BeforeTool,
        "postToolUse" | "afterFileEdit" | "afterMCPExecution" => Moment::AfterTool,
        "stop" if field(payload, "status") == "completed" => Moment::TurnEnd,
        "sessionEnd" => Moment::SessionEnd,
        _ => Moment::Other,
    }
}

fn tool_of(name: &str, payload: &Value, cwd: &str) -> Option<ToolCall> {
    match name {
        "preToolUse" | "postToolUse" => named_tool(payload),
        "afterFileEdit" => file_event("Write", payload, cwd, |path| ToolKind::Writes {
            paths: vec![path],
        }),
        "beforeReadFile" => file_event("Read", payload, cwd, |path| ToolKind::Reads { path }),
        "afterMCPExecution" => mcp_call(payload),
        _ => None,
    }
}

fn named_tool(payload: &Value) -> Option<ToolCall> {
    let name = field(payload, "tool_name");
    if name.is_empty() {
        return None;
    }
    let input = &payload["tool_input"];
    let kind = match name.as_str() {
        "Shell" => ToolKind::Shell {
            command: field(input, "command"),
        },
        _ => ToolKind::Other,
    };
    Some(ToolCall {
        result: answer_text(&payload["tool_output"]),
        input: input.clone(),
        name,
        kind,
    })
}

/// A file event names no tool; it is called by the tool Cursor maps Claude Code's to (`Edit` → `Write`).
fn file_event(
    tool: &str,
    payload: &Value,
    cwd: &str,
    kind: fn(String) -> ToolKind,
) -> Option<ToolCall> {
    let path = field(payload, "file_path");
    if path.is_empty() {
        return None;
    }
    Some(ToolCall::without_result(
        tool.to_owned(),
        kind(absolute(cwd, &path)),
    ))
}

/// An MCP call, named `<server>__<tool>` — the server's key in `mcp.json` beside the tool, the form
/// `council_tools::bare` reads. A tool name already carrying Cursor's `MCP:` prefix (its name for the
/// tool on `preToolUse`) is taken without it.
fn mcp_call(payload: &Value) -> Option<ToolCall> {
    let (server, tool) = (
        field(payload, "mcp_server_name"),
        field(payload, "tool_name"),
    );
    let tool = tool.strip_prefix("MCP:").unwrap_or(&tool);
    if server.is_empty() || tool.is_empty() {
        return None;
    }
    Some(ToolCall {
        name: format!("{server}__{tool}"),
        kind: ToolKind::Other,
        result: answer_text(&json_text(&payload["result_json"])),
        input: json_text(&payload["tool_input"]),
    })
}

/// A value Cursor hands as JSON text, parsed; text that is not JSON stays the text it was.
fn json_text(value: &Value) -> Value {
    match value.as_str() {
        Some(text) => serde_json::from_str(text).unwrap_or_else(|_| value.clone()),
        None => value.clone(),
    }
}

/// Said of the whole hooks level, beside what it lacks (HK-D14, HK invariant 11).
pub const UNVERIFIED: &str = "Council's hooks for Cursor are built from Cursor's documentation (read 2026-11-25) \
and no Cursor session has run them yet: Cursor runs no hook before its sign-in, and Council has no Cursor account to sign in with";

/// What the program cannot do for Cursor (HK invariant 11).
pub const LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),("install-status", Gap::Agent, "no channel from a hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("project-conventions", Gap::Agent, "Cursor adds no hook text to a prompt (its documentation, beforeSubmitPrompt), and the project's rules are to reach it by refusing a turn's first tool call — a hand-over not built for this agent — so no rules arrive with a prompt"),
    ("context", Gap::Agent, "Cursor's documentation gives a hook no text for the model before a tool runs (preToolUse carries a refusal's reason only), so the file's context is not registered"),
    ("recall-trigger", Gap::Agent, "a recollection is said beside the call that acts, the channel a file's context needs, and Cursor gives a hook none before a tool runs (its documentation, preToolUse), so it is not registered"),
    ("kb-gate", Gap::Council, "the gate judges by the agent's own files — its transcript of knowledge calls, where it registers Council's MCP server, how the person waives the gate, its subagents' definitions — and for Cursor those readers are not built, so the KB-first gate is not registered"),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("knowledge-read", Gap::Agent, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    ("deliver-to-agent", Gap::Council, "whether Cursor hands a preToolUse refusal's reason (agent_message) to the model is documented but not seen live, so the hand-over of what Council holds for the session by refusing a call is not registered"),
    ("agent-telemetry:file-reads", Gap::Agent, "Cursor's documentation names a read's file only before the read (beforeReadFile) and shows no input of its Read tool after one, so the files a session read are not recorded"),
];
