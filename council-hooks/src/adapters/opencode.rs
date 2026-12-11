//! The `opencode` dialect: the payload Council's server plugin for opencode V2
//! (`scripts/hooks/ai-council-conventions/opencode_plugin/ai-council.js`) builds from opencode's hook
//! events, and the edit of the event the plugin applies. Measured on opencode 2.3.2 in a sandbox, on a
//! fake model (HK-6.7, `tests/payloads/opencode/`):
//!
//! - the plugin sends `hook_event_name` (`session.prompt`, `session.context`, `permission.evaluate`,
//!   `tool.execute.before`, `tool.execute.after`), `session_id`, `cwd` (the plugin's
//!   `ctx.location.directory`, the session's directory) and `event` — opencode's own fields;
//! - the gate is `permission.evaluate`: `action` is `shell`, `edit` (a write too) or `read`, and
//!   `resources` holds the command or the paths; the tool hooks name `tool` and its `input`;
//! - `session.context` runs before every model call, and text appended to its `system` reaches the
//!   model on that call; it is not kept in the history;
//! - `plugin.setup` is the plugin's own moment, not opencode's: the plugin sends it once, with no
//!   session and no event fields, when opencode loads it — opencode V2 has no session start.
//!
//! What it does not do: read an end of the turn — opencode has none (HK-D6) — or a turn id. Nor read
//! `tool.execute.before` as the moment before a tool: `permission.evaluate` is, and both fire for one
//! call. Nor render a refusal: `effect: "deny"` with a `message` on `permission.evaluate` arrives with
//! the first hook that needs it (HK-3).

use serde_json::{json, Value};

use super::{absolute, text_at};
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::{answer_text, field};
use crate::process::ClientProcess;

pub struct Opencode;

/// opencode's process is `opencode` — its `opencode serve` child under `opencode run` — which starts both the
/// hook program and Council's bridge; opencode has no session start, so the marker is written on each
/// prompt (measured on 2.3.2, HK-7.43).
const CLIENT: ClientProcess = ClientProcess {
    names: &["opencode"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

impl Dialect for Opencode {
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
            "permission.evaluate" => gate_tool(&payload),
            "tool.execute.before" | "tool.execute.after" => hook_tool(&payload),
            _ => None,
        };
        Inbound::Event(Event {
            moment: moment_of(&name),
            session_id: field(&payload, "session_id"),
            turn_id: String::new(),
            permission_mode: String::new(),
            held_before: false,
            tool,
            cwd: field(&payload, "cwd"),
            prompt: text_at(&payload, &["event", "prompt", "text"]),
            reader: Reader::default(),
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if event_name != "session.context" {
            return None;
        }
        if reply.context.is_empty() {
            return Some(String::new());
        }
        let part = json!({"type": "text", "text": reply.context});
        Some(format!("{}\n", json!({ "system": [part] })))
    }
}

fn moment_of(name: &str) -> Moment {
    match name {
        "session.prompt" => Moment::Prompt,
        "permission.evaluate" => Moment::BeforeTool,
        "tool.execute.after" => Moment::AfterTool,
        _ => Moment::Other,
    }
}

/// The call a permission is asked for: the action names what it does, the resources what it acts on.
fn gate_tool(payload: &Value) -> Option<ToolCall> {
    let event = &payload["event"];
    let action = field(event, "action");
    if action.is_empty() {
        return None;
    }
    let cwd = field(payload, "cwd");
    let resources: Vec<String> = event["resources"]
        .as_array()
        .map(|all| {
            all.iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();
    let first = resources.first().cloned().unwrap_or_default();
    let kind = match action.as_str() {
        "shell" => ToolKind::Shell { command: first },
        "edit" => ToolKind::Writes {
            paths: resources.iter().map(|path| absolute(&cwd, path)).collect(),
        },
        "read" => ToolKind::Reads {
            path: absolute(&cwd, &first),
        },
        _ => ToolKind::Other,
    };
    Some(ToolCall::without_result(action, kind))
}

/// The call a tool hook is about: opencode's tool name and its input.
fn hook_tool(payload: &Value) -> Option<ToolCall> {
    let event = &payload["event"];
    let name = field(event, "tool");
    if name.is_empty() {
        return None;
    }
    let (cwd, input) = (field(payload, "cwd"), &event["input"]);
    let kind = match name.as_str() {
        "shell" => ToolKind::Shell {
            command: field(input, "command"),
        },
        "write" | "edit" => ToolKind::Writes {
            paths: vec![absolute(&cwd, &field(input, "path"))],
        },
        "read" => ToolKind::Reads {
            path: absolute(&cwd, &field(input, "path")),
        },
        _ => ToolKind::Other,
    };
    let result = answer_text(&event["result"]);
    Some(ToolCall {
        name,
        kind,
        result,
        input: input.clone(),
    })
}

/// The hooks of the program opencode cannot run, and why (HK invariant 11).
pub const LACKS: &[Lack] = &[("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),("install-status", Gap::Agent, "no channel from a hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("project-conventions", Gap::Agent, "opencode V2 hands the model a hook's text for one model call only and keeps none of it in the history (measured on 2.3.2), while a rule handed over is not handed again in the window — so a rule would be recorded as held and be gone"),
    ("completion-check", Gap::Agent, "opencode V2 has no end of a turn a hook could hold, so there is no moment to hand the checklist over"),
    ("cleanup-dedup", Gap::Agent, "opencode V2 hands a plugin no event at a session's start or end (measured on 2.3.2), so its sessions' state is dropped only by another agent's sweep of sessions untouched for two hours, or stays in the temporary directory"),
    (
        "context", Gap::Agent,
        "opencode V2 adds a plugin's text to the model only through session.context (measured on 2.3.2), so a file's context cannot arrive with the call that touches it",
    ),
    (
        "recall-trigger", Gap::Agent,
        "a recollection is said beside the call that acts, the channel a file's context needs: opencode V2 adds a plugin's text to the model only through session.context (measured on 2.3.2), so a file's context cannot arrive with the call that touches it",
    ),
    (
        "kb-gate", Gap::Council,
        "the gate judges by the agent's own files — its transcript of knowledge calls, where it registers Council's MCP server, how the person waives the gate, its subagents' definitions — and for opencode those readers are not built, so the KB-first gate is not registered",
    ),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("knowledge-read", Gap::Agent, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    (
        "deliver-to-agent", Gap::Agent,
        "opencode V2 adds a plugin's text to the model only through session.context (measured on 2.3.2), so a refusal before a call cannot hand material over",
    ),
    (
        "agent-telemetry:session-start-and-end", Gap::Agent,
        "opencode V2 hands a plugin no event at a session's start or end, so a session's start and end are not recorded, and its events wait for another hook to find the project (measured on 2.3.2)",
    ),
    (
        "finish-analysis", Gap::Agent,
        "opencode V2 hands a plugin no event at the end of a turn, so the turn's changed files are not sent as one batch",
    ),
    (
        "knowledge-render-report", Gap::Agent,
        "opencode V2 hands a plugin no event at the end of a turn, so the render reports of a turn are not sent at its end",
    ),
];
