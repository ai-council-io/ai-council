//! Devin's side of the Claude dialect: the form of an answer its documentation names, what the
//! program cannot do for it (HK invariant 11), and why none of it is checked live. Built from Devin
//! CLI 3000.16.11's documentation and the field names in its binary (HK-7.35, decision HK-D22): Devin
//! runs no hook before its sign-in, so no payload of it is recorded (`tests/payloads/devin/README.md`).
//!
//! What it does not do: print anything the documentation does not name. Text reaches the agent's
//! context in a `hookSpecificOutput` envelope on the prompt, the session's start and after a call
//! only; plain stdout is not documented (the binary calls it "not a JSON hook output object"). A
//! refusal and a held turn ride in a top-level `decision: block`. No channel to the person is
//! documented, so a line for the person alone is not printed.

use serde_json::json;

use crate::event::Reply;
use crate::functions::{Gap, Lack};

/// Why Devin's hooks are said to be unchecked, beside what the agent lacks (HK-D22).
pub const UNVERIFIED: &str = "Council's hooks for Devin are built from Devin's documentation (read 2026-12-02) \
and no Devin session has run them yet: Devin runs no hook before its sign-in, and Council has no Devin account to sign in with";

/// The events whose `additionalContext` the documentation says reaches the agent's context.
const CONTEXT_EVENTS: [&str; 3] = ["UserPromptSubmit", "SessionStart", "PostToolUse"];

/// What the hook prints for Devin: one JSON object, or nothing when there is nothing for the model.
pub fn render(event_name: &str, reply: &Reply) -> String {
    let block = match event_name {
        "Stop" => reply.hold.as_deref(),
        "PreToolUse" => reply.refusal.as_deref(),
        _ => None,
    };
    if let Some(reason) = block.filter(|reason| !reason.is_empty()) {
        return format!("{}\n", json!({"decision": "block", "reason": reason}));
    }
    if reply.context.is_empty() || !CONTEXT_EVENTS.contains(&event_name) {
        return String::new();
    }
    let envelope = json!({"hookSpecificOutput": {
        "hookEventName": event_name,
        "additionalContext": reply.context,
    }});
    format!("{envelope}\n")
}

/// Why the hooks that read the agent's own session record are not registered for Devin.
const NO_RECORD_READER: &str = "the form of Devin's own session record is not documented, and the readers of an agent's session record are not built for it";

pub const DEVIN_LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("install-status", Gap::Council, "no channel from a hook to the person in a Devin session is documented; the same problems reach the person in Council, Profile → My computers"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("kb-gate", Gap::Council, "the gate judges by the agent's own session record of knowledge calls, and the form of Devin's record is not documented, so the KB-first gate is not registered"),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("context", Gap::Council, "a file's knowledge rides beside the call before it runs, and Devin's documentation names no text a hook adds there — it would have to be handed over by a refusal, which needs a reader of Devin's session record"),
    ("knowledge-read", Gap::Council, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    ("recall-trigger", Gap::Council, NO_RECORD_READER),
    ("deliver-to-agent", Gap::Council, NO_RECORD_READER),
];
