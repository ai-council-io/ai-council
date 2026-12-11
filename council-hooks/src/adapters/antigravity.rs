//! Antigravity CLI's dialect: the payload of the hooks it runs from `~/.gemini/config/hooks.json`, and
//! the answers it acts on. Measured on Antigravity CLI 1.5.14 in a sandbox, on a fake Gemini API
//! (HK-6.9, `tests/payloads/antigravity/`):
//!
//! - the event is `hookEventName`; the session `conversationId`; `cwd` is the session's directory;
//! - `PreInvocation` runs before every model call, `invocationNum` counting from 0: the first is the
//!   prompt, the rest continue the turn; `Stop` ends the turn; there is no end of session;
//! - the tool is `toolCall.name` with `toolCall.args`: `run_command` (`CommandLine`), `write_file` and
//!   `edit_file` (`Path`), `read_file` (`Path`) — paths absolute, as the tools refuse relative ones;
//! - a `systemMessage` step in `injectSteps`, from `PreInvocation` or `SessionStart`, reaches the model
//!   and stays in the conversation.
//!
//! What it does not do: read a turn id — none is handed over. Nor render a refusal or a held turn:
//! `{"decision": "deny", "reason"}` on `PreToolUse` and `{"decision": "continue"}` on `Stop` arrive
//! with the first hook that needs them (HK-3).

use serde_json::{json, Value};

use super::absolute;
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::field;
use crate::process::ClientProcess;

pub struct Antigravity;

/// Antigravity CLI's process is `agy` where its official installer put it (a copy of the archive's
/// binary) and `antigravity` where it runs from the archive; it starts its hooks through `sh -c` (in
/// `~/.gemini/config`) and Council's bridge directly; the session is the payload's `conversationId`
/// (measured on 1.5.x, HK-7.43).
const CLIENT: ClientProcess = ClientProcess {
    names: &["antigravity", "agy"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

impl Dialect for Antigravity {
    fn client(&self) -> Option<ClientProcess> {
        Some(CLIENT)
    }

    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let name = field(&payload, "hookEventName");
        Inbound::Event(Event {
            moment: moment_of(&name, &payload),
            session_id: field(&payload, "conversationId"),
            turn_id: String::new(),
            permission_mode: String::new(),
            held_before: payload["continuationActive"].as_bool() == Some(true),
            tool: tool_of(&payload),
            cwd: field(&payload, "cwd"),
            prompt: None,
            reader: Reader::default(),
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if !matches!(event_name, "PreInvocation" | "SessionStart") {
            return None;
        }
        if reply.context.is_empty() {
            return Some(String::new());
        }
        let step = json!({"systemMessage": {"systemMessage": reply.context}});
        Some(format!("{}\n", json!({ "injectSteps": [step] })))
    }
}

fn moment_of(name: &str, payload: &Value) -> Moment {
    match name {
        "SessionStart" => Moment::SessionStart,
        "PreInvocation" if payload["invocationNum"].as_u64() == Some(0) => Moment::Prompt,
        "PreInvocation" => Moment::Continuation,
        "PreToolUse" => Moment::BeforeTool,
        "PostToolUse" => Moment::AfterTool,
        "Stop" => Moment::TurnEnd,
        _ => Moment::Other,
    }
}

fn tool_of(payload: &Value) -> Option<ToolCall> {
    let call = &payload["toolCall"];
    let name = field(call, "name");
    if name.is_empty() {
        return None;
    }
    let (cwd, args) = (field(payload, "cwd"), &call["args"]);
    let kind = match name.as_str() {
        "run_command" => ToolKind::Shell {
            command: field(args, "CommandLine"),
        },
        "write_file" | "edit_file" => ToolKind::Writes {
            paths: vec![absolute(&cwd, &field(args, "Path"))],
        },
        "read_file" => ToolKind::Reads {
            path: absolute(&cwd, &field(args, "Path")),
        },
        _ => ToolKind::Other,
    };
    Some(ToolCall::without_result(name, kind))
}

/// The hooks of the program this agent cannot run, and why (HK invariant 11).
pub const LACKS: &[Lack] = &[("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),("install-status", Gap::Agent, "no channel from a hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("completion-check", Gap::Council, "whether the reason of Antigravity's answer that continues a turn (decision: continue) reaches the model is not measured yet, so a checklist could hold the turn without telling the model why (1.5.14)"),
    ("cleanup-dedup:session-end", Gap::Agent, "Antigravity hands a hook no session end (measured on 1.5.14), so a session's own state is not dropped when it ends but dropped by the sweep of sessions untouched for two hours that any agent's session start or end runs"),
    (
        "context", Gap::Council,
        "a hook's text is measured reaching the model only from PreInvocation (1.5.14); whether a PreToolUse hook's text does is not established, so the file's context is not registered",
    ),
    (
        "recall-trigger", Gap::Council,
        "a recollection is said beside the call that acts, the channel a file's context needs: a hook's text is measured reaching the model only from PreInvocation (1.5.14); whether a PreToolUse hook's text does is not established, so the file's context is not registered",
    ),
    (
        "kb-gate", Gap::Council,
        "the gate judges by the agent's own files — its transcript of knowledge calls, where it registers Council's MCP server, how the person waives the gate, its subagents' definitions — and for Antigravity those readers are not built, so the KB-first gate is not registered",
    ),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("knowledge-read", Gap::Council, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    (
        "deliver-to-agent", Gap::Council,
        "whether Antigravity hands a PreToolUse refusal's reason to the model is not measured yet, so the hand-over of what Council holds for the session is not registered",
    ),
    (
        "agent-telemetry:prompt-size", Gap::Agent,
        "Antigravity hands a hook no prompt text, so a prompt's size is not recorded (measured on 1.5.14)",
    ),
    (
        "agent-telemetry:session-end", Gap::Agent,
        "Antigravity hands a hook no session end, so a session's end is not recorded (measured on 1.5.14)",
    ),
    (
        "knowledge-tree", Gap::Agent,
        "Antigravity hands a hook no tool answer after a tool, so the entries a knowledge write produced are not known (measured on 1.5.14)",
    ),
    (
        "knowledge-provenance", Gap::Agent,
        "Antigravity hands a hook no tool answer after a tool, so the entry a knowledge write produced is not known (measured on 1.5.14)",
    ),
    (
        "session-link", Gap::Council,
        "Antigravity calls MCP tools through call_mcp_tool, and a hook payload of that call has not been recorded, so the Council tool behind it is not read",
    ),
];
