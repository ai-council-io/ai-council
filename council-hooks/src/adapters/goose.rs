//! Goose's dialect: the payload of the hooks Goose runs from a plugin's `hooks/hooks.json`
//! (`~/.agents/plugins/<plugin>/`), and the answers it acts on. Measured on Goose 1.61.1 in a
//! sandbox, on a fake OpenAI-compatible model, `goose run` and `goose session` (HK-7.35 part 6,
//! `tests/payloads/goose/`), and read in its source at that tag (`crates/goose/src/hooks/mod.rs`):
//!
//! - the fields are Goose's own: `event`, `session_id`, `tool_call_id`, `tool_name`, `tool_input`,
//!   `message` (the prompt), `working_dir`; no transcript, no turn, and no answer of a finished call;
//! - the tools are `shell` (`command`), `write` and `edit` (`path`, as the model gave it); there is no
//!   tool that reads a file;
//! - Goose fires `SessionStart` twice over: when a window opens (`goose session`), with no
//!   `working_dir`, collecting `{"banner": …}` lines it shows the person; and before a saved prompt
//!   (`goose run`), with `working_dir`, reading nothing. The second is named `SessionStart:prompt`
//!   here, so a hook keeps for a window what nobody would read;
//! - `SessionEnd` carries no `working_dir` either; Goose runs a hook in its own directory, the
//!   session's, so that directory stands in;
//! - a hook's text reaches the model only as a refusal before a call (`decision: block`, shown as
//!   "Tool call denied by policy hook … Do not retry") and as a hold of the turn's end (the same
//!   answer on `Stop`), 400 000 characters whole each (2026-12-02); on `PreToolUse` anything else on
//!   stdout is a failed hook to Goose. What a hook prints on a prompt or after a call reaches nobody;
//! - the session id is a day and a number in the person's own Goose database (`20261202_1`), the
//!   same in every HOME measured, so it is local to the install (`local_sessions`).
//!
//! What it does not do: say that a turn's end follows a held one — Goose names no such thing, and
//! caps the holds in a row itself (eight); a hook that holds keeps its own count.

use serde_json::{json, Value};

use super::absolute;
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::field;
use crate::process::ClientProcess;

pub struct Goose;

/// A session start Goose fires before a saved prompt, whose output nobody reads.
const START_BEFORE_A_PROMPT: &str = "SessionStart:prompt";

/// Goose's process is `goose`; it starts its hooks through `sh -c` and Council's bridge directly; the
/// session is the payload's, keyed with the install's mark like every Goose session (measured on 1.61.1,
/// HK-7.43).
const CLIENT: ClientProcess = ClientProcess {
    names: &["goose"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

impl Dialect for Goose {
    fn client(&self) -> Option<ClientProcess> {
        Some(CLIENT)
    }

    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let working_dir = field(&payload, "working_dir");
        let name = name_of(&field(&payload, "event"), !working_dir.is_empty());
        let cwd = if working_dir.is_empty() {
            here()
        } else {
            working_dir
        };
        let prompt = (name == "UserPromptSubmit").then(|| field(&payload, "message"));
        Inbound::Event(Event {
            moment: moment_of(&name),
            session_id: field(&payload, "session_id"),
            turn_id: String::new(),
            permission_mode: String::new(),
            held_before: false,
            tool: tool_of(&payload, &cwd),
            cwd,
            prompt,
            reader: Reader {
                call_id: field(&payload, "tool_call_id"),
                ..Reader::default()
            },
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        match event_name {
            "SessionStart" => Some(banner(reply)),
            "PreToolUse" => Some(blocked(reply.refusal.as_deref())),
            "Stop" => Some(blocked(reply.hold.as_deref())),
            _ => None,
        }
    }

    fn local_sessions(&self) -> bool {
        true
    }
}

fn name_of(event: &str, has_working_dir: bool) -> String {
    if event == "SessionStart" && has_working_dir {
        return START_BEFORE_A_PROMPT.to_owned();
    }
    event.to_owned()
}

/// The hook's own directory: Goose's, which is the session's.
fn here() -> String {
    std::env::current_dir()
        .map(|dir| crate::path_text::forward(&dir.to_string_lossy()))
        .unwrap_or_default()
}

fn moment_of(name: &str) -> Moment {
    match name {
        "SessionStart" | START_BEFORE_A_PROMPT => Moment::SessionStart,
        "UserPromptSubmit" => Moment::Prompt,
        "PreToolUse" => Moment::BeforeTool,
        "PostToolUse" => Moment::AfterTool,
        "Stop" => Moment::TurnEnd,
        "SessionEnd" => Moment::SessionEnd,
        _ => Moment::Other,
    }
}

fn tool_of(payload: &Value, cwd: &str) -> Option<ToolCall> {
    let name = field(payload, "tool_name");
    if name.is_empty() {
        return None;
    }
    let input = &payload["tool_input"];
    let kind = match name.as_str() {
        "shell" => ToolKind::Shell {
            command: field(input, "command"),
        },
        "write" | "edit" => ToolKind::Writes {
            paths: vec![absolute(cwd, &field(input, "path"))],
        },
        _ => ToolKind::Other,
    };
    Some(ToolCall {
        input: input.clone(),
        ..ToolCall::without_result(name, kind)
    })
}

/// A line for the person, or the text, as a banner; nothing when there is neither.
fn banner(reply: &Reply) -> String {
    let said = reply.said.as_deref().filter(|said| !said.is_empty());
    let text = said.unwrap_or(reply.context.as_str());
    if text.is_empty() {
        return String::new();
    }
    format!("{}\n", json!({ "banner": text }))
}

fn blocked(reason: Option<&str>) -> String {
    reason.map_or_else(String::new, |reason| {
        format!("{}\n", json!({"decision": "block", "reason": reason}))
    })
}

/// What the program cannot do for Goose (HK invariant 11).
pub const LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("install-status:run", Gap::Agent, "Goose shows a hook's banner only when a window opens (goose session); goose run reads nothing a hook prints at the session's start (measured on 1.61.1), so there the same problems reach the person in Council, Profile → My computers"),
    ("project-conventions", Gap::Agent, "Goose carries a hook's text to the model only as a refusal of a call or a hold of the turn's end, and reads nothing printed on a prompt (measured on 1.61.1); rules handed over by refusing a turn's first call need the hand-over built for this agent (deliver-to-agent), so no rules arrive with a prompt"),
    ("doc-reminder", Gap::Agent, "Goose reads nothing a hook prints on a prompt or after a call (measured on 1.61.1), so the reminder has no channel to the model"),
    ("context", Gap::Agent, "Goose reads nothing a hook prints after a call, and before one only a refusal, which Goose words as a policy denial the model must not retry (measured on 1.61.1), so a file's context has no channel beside the call that touches it"),
    ("recall-trigger", Gap::Agent, "a recollection is said beside the call that acts, the channel a file's context needs, and Goose has none (measured on 1.61.1)"),
    ("knowledge-read", Gap::Agent, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    ("deliver-to-agent", Gap::Council, "a refusal's reason reaches Goose's model whole (400 000 characters, measured on 1.61.1), but a hand-over is booked as delivered only when the agent's own record of the session confirms it, and Goose keeps its sessions in a SQLite database the program has no reader for, so nothing is handed over through a refusal"),
    ("kb-gate", Gap::Council, "the gate judges by the agent's own files — its record of knowledge calls, where it registers Council's MCP server, how the person waives the gate — and Goose keeps its sessions in a SQLite database the program has no reader for, so the KB-first gate is not registered"),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("knowledge-tree", Gap::Agent, "Goose hands a hook no answer of the call it ran (measured on 1.61.1), so the entry a knowledge write produced is not known"),
    ("knowledge-provenance", Gap::Agent, "Goose hands a hook no answer of the call it ran (measured on 1.61.1), so the entry a knowledge write produced is not known"),
];
