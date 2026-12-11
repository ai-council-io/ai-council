//! The `cline` dialect: the payload Cline hands a hook file on stdin and the answer it reads back.
//! Measured on Cline CLI 3.0.76 (`@cline/core` 0.2.2) in a sandbox, on a fake model (HK-7.35 part 13,
//! `tests/payloads/cline/`):
//!
//! - one file per event, named after it, in `~/Documents/Cline/Hooks` or `~/.cline/hooks`; Cline reads
//!   the file's `#!` line itself, splits it at spaces and runs it with the file's path last, so Council's
//!   file runs `council-hooks hook-file <file>`, which runs the hooks the file lists (`hook_file.rs`)
//!   and asks this dialect to `merge` their answers into the one Cline reads;
//! - `hookName` is Cline's own event (`agent_start`, `prompt_submit`, `tool_call`, `tool_result`,
//!   `agent_end`, `session_shutdown`); the session is `sessionContext.rootSessionId`, the directory
//!   `workspaceRoots[0]`; the call is `tool_call`/`tool_result` (`run_commands`, `editor`, `read_files`,
//!   an MCP tool as `<server>__<tool>`);
//! - the answer `{"contextModification": …}` of `tool_call` and `tool_result` reaches the model as a
//!   message after the tool's answer and stays in the history; Cline runs every other event detached and
//!   reads nothing back.
//!
//! The event names and fields of the VS Code extension's documented hooks (`hookName: "PreToolUse"`,
//! `preToolUse.toolName`, `parameters` as strings; `execute_command`, `write_to_file`, `read_file`) are
//! read too: Cline's core still sends those fields beside its own. Not recorded — no extension ran here.
//!
//! What it does not do: render a refusal or a held turn. `cancel` stops Cline's whole run, not one call
//! (by its code), and the end of a turn is detached, so neither is registered for Cline.

use serde_json::{json, Value};

use super::{absolute, text_at};
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::{answer_text, field};

pub struct Cline;

const ANSWER: &str = "contextModification";

impl Dialect for Cline {
    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let name = field(&payload, "hookName");
        let cwd = answer_text(&payload["workspaceRoots"][0]);
        let session = text_at(&payload, &["sessionContext", "rootSessionId"])
            .unwrap_or_else(|| field(&payload, "taskId"));
        let tool = tool_of(&payload, &cwd);
        let reader = Reader {
            call_id: tool.as_ref().map(|_| call_id(&payload)).unwrap_or_default(),
            agent_id: match payload["parent_agent_id"].is_string() {
                true => field(&payload, "agent_id"),
                false => String::new(),
            },
            ..Reader::default()
        };
        Inbound::Event(Event {
            moment: moment_of(&name),
            session_id: session,
            turn_id: String::new(),
            permission_mode: String::new(),
            held_before: false,
            tool,
            cwd,
            prompt: text_at(&payload, &["userPromptSubmit", "prompt"]),
            reader,
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if moment_of(event_name) != Moment::BeforeTool && moment_of(event_name) != Moment::AfterTool
        {
            return None;
        }
        if reply.context.is_empty() {
            return Some(String::new());
        }
        Some(format!("{}\n", json!({ ANSWER: reply.context })))
    }

    fn merge(&self, answers: &[String]) -> String {
        let texts: Vec<String> = answers
            .iter()
            .filter_map(|answer| serde_json::from_str::<Value>(answer.trim()).ok())
            .filter_map(|answer| text_at(&answer, &[ANSWER]))
            .filter(|text| !text.is_empty())
            .collect();
        match texts.is_empty() {
            true => String::new(),
            false => format!("{}\n", json!({ ANSWER: texts.join("\n\n") })),
        }
    }
}

fn moment_of(name: &str) -> Moment {
    match name {
        "agent_start" | "agent_resume" | "TaskStart" | "TaskResume" => Moment::SessionStart,
        "prompt_submit" | "UserPromptSubmit" => Moment::Prompt,
        "tool_call" | "PreToolUse" => Moment::BeforeTool,
        "tool_result" | "PostToolUse" => Moment::AfterTool,
        "agent_end" | "TaskComplete" => Moment::TurnEnd,
        "session_shutdown" | "SessionShutdown" => Moment::SessionEnd,
        _ => Moment::Other,
    }
}

fn call_id(payload: &Value) -> String {
    text_at(payload, &["tool_call", "id"])
        .or_else(|| text_at(payload, &["tool_result", "id"]))
        .unwrap_or_default()
}

/// The call a tool event is about: Cline's own `tool_call`/`tool_result`, or the extension's
/// documented `preToolUse`/`postToolUse`, whose parameters are strings (a list arrives as JSON text).
fn tool_of(payload: &Value, cwd: &str) -> Option<ToolCall> {
    let (name, input, result) = match (&payload["tool_call"], &payload["tool_result"]) {
        (Value::Object(call), _) | (_, Value::Object(call)) => (
            call.get("name").map(answer_text).unwrap_or_default(),
            call.get("input").cloned().unwrap_or(Value::Null),
            call.get("output").map(answer_text).unwrap_or_default(),
        ),
        _ => {
            let legacy = match &payload["preToolUse"] {
                Value::Object(_) => &payload["preToolUse"],
                _ => &payload["postToolUse"],
            };
            (
                field(legacy, "toolName"),
                legacy["parameters"].clone(),
                field(legacy, "result"),
            )
        }
    };
    if name.is_empty() {
        return None;
    }
    let kind = kind_of(&name, &input, cwd);
    Some(ToolCall {
        name,
        kind,
        result,
        input,
    })
}

fn kind_of(name: &str, input: &Value, cwd: &str) -> ToolKind {
    let path = |key: &str| absolute(cwd, &field(input, key));
    match name {
        "run_commands" => ToolKind::Shell {
            command: listed(&input["commands"])
                .iter()
                .map(answer_text)
                .collect::<Vec<_>>()
                .join("\n"),
        },
        "execute_command" => ToolKind::Shell {
            command: field(input, "command"),
        },
        "editor" | "write_to_file" | "replace_in_file" => ToolKind::Writes {
            paths: vec![path("path")],
        },
        "read_file" => ToolKind::Reads { path: path("path") },
        "read_files" => {
            let files = listed(&input["files"]);
            ToolKind::Reads {
                path: absolute(
                    cwd,
                    &files
                        .first()
                        .map(|file| field(file, "path"))
                        .unwrap_or_default(),
                ),
            }
        }
        _ => ToolKind::Other,
    }
}

/// A list argument: the list itself, or the JSON text the extension's string parameters carry.
fn listed(value: &Value) -> Vec<Value> {
    match value {
        Value::Array(items) => items.clone(),
        Value::String(text) => serde_json::from_str::<Vec<Value>>(text).unwrap_or_default(),
        _ => Vec::new(),
    }
}

/// The hooks of the program Cline cannot run, and why (HK invariant 11).
pub const LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("install-status", Gap::Agent, "Cline runs its session-start hooks detached and reads nothing they print (measured on 3.0.76), so no hook's line reaches the person in the session; the same problems reach the person in Council, Profile → My computers"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("session-marker", Gap::Agent, "Cline starts Council's MCP bridge without the session's id, and no hook of Cline's runs before its first call to publish one (measured on 3.0.76)"),
    ("completion-check", Gap::Agent, "Cline runs the end of a run (TaskComplete) detached and reads nothing it prints (measured on 3.0.76), so no checklist can keep the turn going"),
    ("project-conventions", Gap::Agent, "Cline runs UserPromptSubmit and TaskStart detached and reads nothing they print (measured on 3.0.76), and the project's rules are to reach it by refusing a turn's first tool call — Cline's refusal (cancel) stops the whole run — so no rules arrive with a prompt"),
    ("agent-telemetry:prompt", Gap::Agent, "Cline hands UserPromptSubmit its own completion reminders and not the person's first prompt of a run (measured on 3.0.76), so the size of what the person typed is not recorded"),
    ("deliver-to-agent", Gap::Agent, "the rulebook and queued material are handed over by refusing a call, and Cline's refusal (cancel) stops the whole run, not one call (by Cline's code, 3.0.76)"),
    ("context", Gap::Council, "a tool hook's text reaches Cline's model (measured on 3.0.76), but a file's context is handed once per context window, and the window ends at a compaction the program reads from the agent's record of the session — Cline keeps it in its own data directory (~/.cline/data), which the program has no reader for, so the file's context is not registered"),
    ("recall-trigger", Gap::Council, "a recollection is counted from the agent's own words in its record of the session, and Cline keeps it in its own data directory (~/.cline/data), which the program has no reader for, so no recollection is offered"),
    ("knowledge-read", Gap::Council, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    ("kb-gate", Gap::Council, "the gate judges by the agent's own files — its record of knowledge calls, where it registers Council's MCP server, how the person waives the gate — and for Cline those readers are not built, so the KB-first gate is not registered"),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
];
