//! Crush's dialect: the payload of the hooks Crush runs from `crush.json` (`hooks.<event>`), and the
//! answers it acts on. Everything here was measured on Crush 0.104.0 in a sandbox, on a fake
//! OpenAI-compatible model, `crush run` (HK-7.17, `tests/payloads/crush/`):
//!
//! - the fields are Claude Code's — `hook_event_name`, `session_id`, `cwd`, `tool_name`,
//!   `tool_input`, `tool_use_id`, `tool_response` — under Crush's own names for the turn:
//!   `TurnStart` is the prompt, `TurnEnd` ends the turn; no field names the turn, and `TurnStart`
//!   carries no prompt text;
//! - the tools are `bash` (`command`), `write`, `edit`, `multiedit` (`file_path`) and `view`
//!   (`file_path`, relative when the model gave it so);
//! - a hook's text reaches the model from `PreToolUse` and `PostToolUse` only, appended to the
//!   tool's answer after the tool ran; Crush reads Claude Code's `hookSpecificOutput` envelope.
//!   400 000 characters arrived whole beside a call and in a refusal (2026-11-30), so the adapter
//!   declares no channels;
//! - what a hook prints on `SessionStart`, `TurnStart` or `TurnEnd` reaches no model request, and
//!   `decision: block` on `TurnEnd` holds nothing: Crush only observes those events.
//!
//! What it does not do: render a refusal or a held turn — no hook that refuses is registered for
//! Crush, and its turn end cannot be held.

use serde_json::{json, Value};

use super::absolute;
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::{answer_text, field};
use crate::process::ClientProcess;

pub struct Crush;

/// Crush's process is `crush`; its own shell interpreter starts the program as its direct child, and
/// Council's bridge too (measured on 0.104.0, HK-7.43).
const CLIENT: ClientProcess = ClientProcess {
    names: &["crush"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

impl Dialect for Crush {
    fn client(&self) -> Option<ClientProcess> {
        Some(CLIENT)
    }

    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let name = field(&payload, "hook_event_name");
        Inbound::Event(Event {
            moment: moment_of(&name),
            session_id: field(&payload, "session_id"),
            turn_id: String::new(),
            permission_mode: String::new(),
            held_before: false,
            tool: tool_of(&payload),
            cwd: field(&payload, "cwd"),
            prompt: None,
            reader: Reader {
                call_id: field(&payload, "tool_use_id"),
                ..Reader::default()
            },
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if !matches!(event_name, "PreToolUse" | "PostToolUse") {
            return None;
        }
        if reply.context.is_empty() {
            return Some(String::new());
        }
        let output = json!({"hookEventName": event_name, "additionalContext": reply.context});
        Some(format!("{}\n", json!({ "hookSpecificOutput": output })))
    }
}

fn moment_of(name: &str) -> Moment {
    match name {
        "SessionStart" => Moment::SessionStart,
        "TurnStart" => Moment::Prompt,
        "PreToolUse" => Moment::BeforeTool,
        "PostToolUse" => Moment::AfterTool,
        "TurnEnd" => Moment::TurnEnd,
        "SessionEnd" => Moment::SessionEnd,
        _ => Moment::Other,
    }
}

fn tool_of(payload: &Value) -> Option<ToolCall> {
    let name = field(payload, "tool_name");
    if name.is_empty() {
        return None;
    }
    let (cwd, input) = (field(payload, "cwd"), &payload["tool_input"]);
    let path = || absolute(&cwd, &field(input, "file_path"));
    let kind = match name.as_str() {
        "bash" => ToolKind::Shell {
            command: field(input, "command"),
        },
        "write" | "edit" | "multiedit" => ToolKind::Writes {
            paths: vec![path()],
        },
        "view" => ToolKind::Reads { path: path() },
        _ => ToolKind::Other,
    };
    Some(ToolCall {
        result: answer_text(&payload["tool_response"]),
        input: input.clone(),
        name,
        kind,
    })
}

/// What the program cannot do for Crush (HK invariant 11).
pub const LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("install-status", Gap::Agent, "Crush shows no hook's text to the person in the session (what a hook prints on SessionStart reaches nobody, measured on 0.104.0); the same problems reach the person in Council, Profile → My computers"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("completion-check", Gap::Agent, "Crush only observes the end of a turn: a TurnEnd hook's decision: block holds nothing (measured on 0.104.0), so no checklist can keep the turn going"),
    ("project-conventions", Gap::Agent, "Crush carries no hook text to the model on TurnStart (measured on 0.104.0), and the project's rules are to reach it by refusing a turn's first tool call — a hand-over not built for this agent (deliver-to-agent) — so no rules arrive with a prompt"),
    ("deliver-to-agent", Gap::Council, "a refusal's reason reaches Crush's model whole (400 000 characters, measured on 0.104.0), but a hand-over is booked as delivered only when the agent's own record of the session confirms it, and Crush keeps its session in a SQLite database (.crush/crush.db) the program has no reader for, so nothing is handed over through a refusal"),
    ("context", Gap::Council, "Crush appends a tool hook's text to the tool's answer (measured on 0.104.0), but a file's context is handed once per context window, and the window ends at a compaction the program reads from the agent's record of the session — Crush keeps it in a SQLite database (.crush/crush.db) the program has no reader for, so the file's context is not registered"),
    ("recall-trigger", Gap::Council, "a recollection is counted from the agent's own words in its record of the session, and Crush keeps it in a SQLite database (.crush/crush.db) the program has no reader for, so no recollection is offered"),
    ("knowledge-read", Gap::Council, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    ("kb-gate", Gap::Council, "the gate judges by the agent's own files — its record of knowledge calls, where it registers Council's MCP server, how the person waives the gate — and Crush keeps its session in a SQLite database (.crush/crush.db) the program has no reader for, so the KB-first gate is not registered"),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("agent-telemetry:prompt", Gap::Agent, "Crush hands TurnStart no prompt text (measured on 0.104.0), so the size of what the person typed is not recorded"),
];
