//! Grok Build's dialect: the payload of the hooks Grok runs from `~/.grok/hooks/*.json` and the
//! answers it acts on. Everything here was measured on Grok 1.0.92 in a sandbox, on a fake model
//! (HK-6.3, `tests/payloads/grok-build/`):
//!
//! - the event is `hookEventName` in snake_case (`pre_tool_use`); the turn is `promptId`, sent with
//!   the prompt and with Stop; Grok names its tools itself (`run_terminal_command`, `write`,
//!   `search_replace`, `read_file` with `target_file`);
//! - Stop runs a second time when the session closes, with `reason: shutdown` — that one is not the
//!   end of a turn;
//! - a hook's text reaches the model from the tool events only, in the labelled envelope; what a
//!   hook prints on SessionStart or UserPromptSubmit reaches no model request, so there the answer
//!   is "no channel" and a hook keeps what it had to say;
//! - a PostToolUse text and a held Stop's reason are each kept to their first 10 000 characters,
//!   the rest replaced by `… [+N chars]` (measured 2026-11-27,
//!   knowledge/note/8c18558295374554aac61d89ebe42d94).
//!
//! What it does not do: render a refusal of a tool call. Grok acts on one (the Claude envelope's
//! `permissionDecision: deny`, `{"decision":"deny"}` or exit 2, all measured), and no hook that
//! refuses is registered for Grok.

use serde_json::{json, Value};

use super::{absolute, text_at};
use crate::channel::{Channel, Channels};
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::{answer_text, field};
use crate::process::ClientProcess;

pub struct Grok;

/// Grok Build's process is `grok`; it starts its hooks through `sh -c` and Council's bridge directly,
/// and hands both `GROK_SESSION_ID` — the payload's session is taken (measured on 1.0.92, HK-7.43).
const CLIENT: ClientProcess = ClientProcess {
    names: &["grok"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

impl Dialect for Grok {
    fn client(&self) -> Option<ClientProcess> {
        Some(CLIENT)
    }

    /// Characters, on 1.0.92, beside a call and in a held turn's reason alike; the margin of 100 is
    /// the one Codex's channels keep. No refusal wider than that is measured, so nothing is queued.
    fn channels(&self) -> Option<Channels> {
        Some(Channels {
            beside: Channel::chars(9_900),
            wide: None,
            hold: Some(Channel::chars(9_900)),
        })
    }

    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let name = field(&payload, "hookEventName");
        Inbound::Event(Event {
            moment: moment_of(&name, &payload),
            session_id: field(&payload, "sessionId"),
            turn_id: field(&payload, "promptId"),
            permission_mode: field(&payload, "permissionMode"),
            held_before: payload["stopHookActive"].as_bool() == Some(true),
            tool: tool_of(&payload),
            cwd: field(&payload, "cwd"),
            prompt: text_at(&payload, &["prompt"]),
            reader: Reader::default(),
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        let claude_name = match event_name {
            "pre_tool_use" => "PreToolUse",
            "post_tool_use" => "PostToolUse",
            "stop" => return held(reply),
            _ => return None,
        };
        if reply.context.is_empty() {
            return Some(String::new());
        }
        let out = json!({
            "hookSpecificOutput": {
                "hookEventName": claude_name,
                "additionalContext": reply.context,
            },
        });
        Some(format!("{out}\n"))
    }
}

/// A held end of a turn, `{"decision":"block","reason"}` as Grok acts on it on Stop (measured);
/// nothing else said at a turn's end reaches its model.
fn held(reply: &Reply) -> Option<String> {
    let reason = reply.hold.as_deref()?;
    Some(format!(
        "{}\n",
        json!({"decision": "block", "reason": reason})
    ))
}

fn moment_of(name: &str, payload: &Value) -> Moment {
    match name {
        "session_start" => Moment::SessionStart,
        "user_prompt_submit" => Moment::Prompt,
        "pre_tool_use" => Moment::BeforeTool,
        "post_tool_use" => Moment::AfterTool,
        "stop" if field(payload, "reason") == "end_turn" => Moment::TurnEnd,
        "session_end" => Moment::SessionEnd,
        _ => Moment::Other,
    }
}

fn tool_of(payload: &Value) -> Option<ToolCall> {
    let name = field(payload, "toolName");
    if name.is_empty() {
        return None;
    }
    let input = &payload["toolInput"];
    let cwd = field(payload, "cwd");
    let path = |key: &str| absolute(&cwd, &field(input, key));
    let kind = match name.as_str() {
        "run_terminal_command" => ToolKind::Shell {
            command: field(input, "command"),
        },
        "write" | "search_replace" => ToolKind::Writes {
            paths: vec![path("file_path")],
        },
        "read_file" => ToolKind::Reads {
            path: path("target_file"),
        },
        _ => ToolKind::Other,
    };
    let result = answer_text(&payload["toolResult"]);
    Some(ToolCall {
        input: arguments(&name, input),
        name,
        kind,
        result,
    })
}

/// A call's own arguments. Grok runs an MCP tool through `use_tool`, and its `toolInput` is then
/// `{"tool_name": <the tool>, "tool_input": <its arguments>}` (recorded, `after-mcp-write.json`).
fn arguments(name: &str, input: &Value) -> Value {
    let wraps = input["tool_name"].as_str() == Some(name) && input["tool_input"].is_object();
    if wraps {
        input["tool_input"].clone()
    } else {
        input.clone()
    }
}

/// What the program cannot do for Grok Build (HK invariant 11).
pub const LACKS: &[Lack] = &[("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),("install-status", Gap::Agent, "no channel from a hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("project-conventions", Gap::Agent, "Grok Build carries no hook text to the model on a prompt (measured on 1.0.92), and the project's rules are to reach it by refusing a turn's first tool call — a hand-over not built for this agent — so no rules arrive with a prompt"),
    (
        "context", Gap::Council,
        "whether Grok hands a hook's text to the model before a tool runs is not measured yet, so the file's context is not registered",
    ),
    (
        "recall-trigger", Gap::Council,
        "a recollection is said beside the call that acts, the channel a file's context needs: whether Grok hands a hook's text to the model before a tool runs is not measured yet, so the file's context is not registered",
    ),
    (
        "kb-gate", Gap::Council,
        "the gate judges by the agent's own files — its transcript of knowledge calls, where it registers Council's MCP server, how the person waives the gate, its subagents' definitions — and for Grok Build those readers are not built, so the KB-first gate is not registered",
    ),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("knowledge-read", Gap::Council, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    (
        "deliver-to-agent", Gap::Council,
        "whether Grok hands a PreToolUse refusal's reason to the model is not measured yet, so the hand-over of what Council holds for the session is not registered",
    ),
    (
    "agent-telemetry:first-prompt", Gap::Agent,
    "Grok runs a session's start and its first prompt's hooks together, so the first prompt's size is not recorded when the session's project was not yet known (measured on 1.0.92)",
)];
