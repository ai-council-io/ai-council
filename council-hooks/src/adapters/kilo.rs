//! The `kilo` dialect: the payload Council's plugin for Kilo Code
//! (`scripts/hooks/ai-council-conventions/kilo_plugin/ai-council.js`, the opencode V1 plugin API Kilo
//! carries) builds from Kilo's hooks, and the edit of the hook's output the plugin applies. Measured on
//! Kilo Code CLI 7.8.40 in a sandbox, on a fake model (HK-7.35 part 11, `tests/payloads/kilo-code/`):
//!
//! - the plugin sends `hook_event_name` (`chat.message`, `experimental.chat.system.transform`,
//!   `tool.execute.before`, `tool.execute.after`, the bus events `session.created` and
//!   `session.idle`), `session_id`, `cwd` (the plugin's `ctx.directory`, the session's directory) and
//!   `event` — Kilo's own fields: `parts` of the person's message, a tool's `args` and its answer
//!   (`output`, a string for a built-in tool and the content list for an MCP one);
//! - a text part appended to the person's message in `chat.message` reaches the model and stays in
//!   the history for the rest of the session;
//! - `session.idle` is published after the turn ended; `plugin.setup` is the plugin's own moment, sent
//!   once with no session when Kilo loads the plugin.
//!
//! What it does not do: hold the end of a turn — nothing in Kilo's plugin API can (HK-D6) — or render
//! a refusal: a hook throwing in `tool.execute.before` stops the call and hands the model its text
//! (measured), and arrives with the first hook that needs it.

use serde_json::{json, Value};

use super::{absolute, text_at};
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::{answer_text, field};
use crate::process::ClientProcess;

pub struct Kilo;

/// Kilo Code's process is `kilo`, which starts both the hook program and Council's bridge (measured on
/// 7.8.40, HK-7.43).
const CLIENT: ClientProcess = ClientProcess {
    names: &["kilo"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

impl Dialect for Kilo {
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
            "tool.execute.before" | "tool.execute.after" => tool_of(&payload),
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
            prompt: prompt_of(&payload),
            reader: Reader::default(),
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if event_name != "chat.message" {
            return None;
        }
        if reply.context.is_empty() {
            return Some(String::new());
        }
        let part = json!({"type": "text", "text": reply.context});
        Some(format!("{}\n", json!({ "parts": [part] })))
    }
}

fn moment_of(name: &str) -> Moment {
    match name {
        "session.created" => Moment::SessionStart,
        "chat.message" => Moment::Prompt,
        "tool.execute.before" => Moment::BeforeTool,
        "tool.execute.after" => Moment::AfterTool,
        "session.idle" => Moment::TurnEnd,
        _ => Moment::Other,
    }
}

/// The person's text: the text parts of their message, in order.
fn prompt_of(payload: &Value) -> Option<String> {
    let parts = payload["event"]["parts"].as_array()?;
    let texts: Vec<String> = parts
        .iter()
        .filter(|part| part["type"] == "text")
        .filter_map(|part| text_at(part, &["text"]))
        .collect();
    (!texts.is_empty()).then(|| texts.join("\n"))
}

/// The call a tool hook is about: Kilo's tool name, its arguments and, after it ran, its answer.
fn tool_of(payload: &Value) -> Option<ToolCall> {
    let event = &payload["event"];
    let name = field(event, "tool");
    if name.is_empty() {
        return None;
    }
    let (cwd, args) = (field(payload, "cwd"), &event["args"]);
    let kind = match name.as_str() {
        "bash" => ToolKind::Shell {
            command: field(args, "command"),
        },
        "write" | "edit" => ToolKind::Writes {
            paths: vec![absolute(&cwd, &field(args, "filePath"))],
        },
        "read" => ToolKind::Reads {
            path: absolute(&cwd, &field(args, "filePath")),
        },
        _ => ToolKind::Other,
    };
    Some(ToolCall {
        name,
        kind,
        result: answer_text(&event["output"]),
        input: args.clone(),
    })
}

/// The hooks of the program Kilo cannot run, and why (HK invariant 11).
pub const LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("install-status", Gap::Agent, "no channel from a hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("completion-check", Gap::Agent, "Kilo publishes the end of a turn (session.idle) after the turn ended, and nothing in its plugin API holds it (measured on 7.8.40), so there is no moment to hand the checklist over"),
    (
        "context", Gap::Agent,
        "Kilo hands a plugin no channel for text before a call: tool.execute.before can only stop the call or change its arguments (measured on 7.8.40), so a file's context cannot arrive with the call that touches it",
    ),
    (
        "recall-trigger", Gap::Agent,
        "a recollection is said beside the call that acts, and Kilo hands a plugin no channel for text before a call (measured on 7.8.40)",
    ),
    (
        "kb-gate", Gap::Council,
        "the gate judges by the agent's own files — its record of knowledge calls, where it registers Council's MCP server, how the person waives the gate — and for Kilo those readers are not built, so the KB-first gate is not registered",
    ),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("knowledge-read", Gap::Agent, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    (
        "deliver-to-agent", Gap::Council,
        "the rulebook and queued material are handed over by refusing a call, and the refusal is built with the KB-first gate's readers, which are not built for Kilo (kb-gate)",
    ),
    (
        "agent-telemetry:session-end", Gap::Agent,
        "Kilo publishes no end of a session to a plugin (measured on 7.8.40), so a session's end is not recorded",
    ),
    (
        "cleanup-dedup:session-end", Gap::Agent,
        "Kilo publishes no end of a session to a plugin (measured on 7.8.40), so its sessions' state is dropped only by the sweep of sessions untouched for two hours",
    ),
];
