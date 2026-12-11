//! Gemini CLI's dialect: the payload of the command hooks it runs from `settings.json`, and the answers
//! it acts on. Measured on Gemini CLI 0.70.0 in a sandbox, on a fake Gemini API (HK-6.9,
//! `tests/payloads/gemini-cli/`):
//!
//! - the fields are Claude Code's — `session_id`, `cwd` (the session's directory), `hook_event_name`,
//!   `tool_name`, `tool_input` — under Gemini's own event names: `BeforeAgent` is the prompt,
//!   `BeforeTool` / `AfterTool` the tool events, `AfterAgent` ends the turn;
//! - the tools are `run_shell_command` (`command`), `write_file` and `replace` (`file_path`) and
//!   `read_file` (`file_path`), paths relative to `cwd`;
//! - `hookSpecificOutput.additionalContext` reaches the model from `SessionStart`, `BeforeAgent` and
//!   `AfterTool`; stdout must hold JSON alone;
//! - a held turn's reason (`{"decision": "deny", "reason"}` on `AfterAgent`) reached the model whole
//!   at 1 500 018 characters (2026-11-27, knowledge/note/8c18558295374554aac61d89ebe42d94), so the
//!   adapter declares no channels and the completion checklist is held whole.
//!
//! What it does not do: read a turn id — none is handed over. Nor render a refusal on `BeforeTool`:
//! no hook that refuses is registered for Gemini CLI.

use serde_json::{json, Value};

use super::{absolute, text_at};
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};

/// The hooks of the program Gemini CLI cannot serve, each with why (HK invariant 11).
pub const LACKS: &[Lack] = &[("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),("install-status", Gap::Agent, "no channel from a hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("project-conventions", Gap::Council, "whether Gemini CLI keeps a prompt hook's text in the history for the later model calls of a session is not measured yet, and a rule handed over is not handed again in the window, so no rules are registered on the prompt"),
    (
    "context", Gap::Agent,
    "Gemini CLI hands a hook's text to the model from SessionStart, BeforeAgent and AfterTool, not from BeforeTool (measured on 0.70.0), so a file's context cannot arrive before the call that touches it",
),
(
    "recall-trigger", Gap::Agent,
    "a recollection is said beside the call that acts, the channel a file's context needs: Gemini CLI hands a hook's text to the model from SessionStart, BeforeAgent and AfterTool, not from BeforeTool (measured on 0.70.0), so a file's context cannot arrive before the call that touches it",
),
(
    "kb-gate", Gap::Council,
    "the gate judges by the agent's own files — its transcript of knowledge calls, where it registers Council's MCP server, how the person waives the gate, its subagents' definitions — and for Gemini CLI those readers are not built, so the KB-first gate is not registered",
),
("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
("knowledge-read", Gap::Agent, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
(
    "deliver-to-agent", Gap::Agent,
    "Gemini CLI hands a hook's text to the model from SessionStart, BeforeAgent and AfterTool, not from BeforeTool (measured on 0.70.0), so a refusal before a call cannot hand material over",
)];
use crate::hook::Dialect;
use crate::json::{answer_text, field};
use crate::process::ClientProcess;

pub struct Gemini;

/// Gemini CLI is a script Node runs (`node …/.bin/gemini`); it relaunches itself as a child under the same
/// command line with more memory, and both its hooks (through `bash -c`) and Council's bridge are that
/// child's children; its hooks get `GEMINI_SESSION_ID`, but the payload's session is taken, as for every
/// agent but Claude Code (measured on 0.70.0, HK-7.43).
const CLIENT: ClientProcess = ClientProcess {
    names: &["gemini"],
    pid_var: None,
    session_var: None,
    script: true,
    helper_runs_hooks: false,
};

impl Dialect for Gemini {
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
            held_before: payload["stop_hook_active"].as_bool() == Some(true),
            tool: tool_of(&payload),
            cwd: field(&payload, "cwd"),
            prompt: text_at(&payload, &["prompt"]),
            reader: Reader::default(),
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if event_name == "AfterAgent" {
            let reason = reply.hold.as_deref()?;
            return Some(format!(
                "{}\n",
                json!({"decision": "deny", "reason": reason})
            ));
        }
        if !matches!(event_name, "SessionStart" | "BeforeAgent" | "AfterTool") {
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
        "BeforeAgent" => Moment::Prompt,
        "BeforeTool" => Moment::BeforeTool,
        "AfterTool" => Moment::AfterTool,
        "AfterAgent" => Moment::TurnEnd,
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
    let kind = match name.as_str() {
        "run_shell_command" => ToolKind::Shell {
            command: field(input, "command"),
        },
        "write_file" | "replace" => ToolKind::Writes {
            paths: vec![absolute(&cwd, &field(input, "file_path"))],
        },
        "read_file" => ToolKind::Reads {
            path: absolute(&cwd, &field(input, "file_path")),
        },
        _ => ToolKind::Other,
    };
    let result = answer_text(&payload["tool_response"]);
    Some(ToolCall {
        name,
        kind,
        result,
        input: input.clone(),
    })
}
