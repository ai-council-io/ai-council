//! Kiro's side of the Claude dialect: the form of an answer Kiro reads, what the program cannot do for
//! it (HK invariant 11), and why none of it is checked live. Built from the agent engine Kiro CLI 3.8.1
//! carries in its binary (`acp-server.js`: `buildHookInput`, `exitEffect`) and kiro.dev's documentation
//! (HK-7.35, decision HK-D22): Kiro runs no turn before its sign-in, so no payload of it is recorded
//! (`tests/payloads/kiro/README.md`).
//!
//! What it does not do: print anything Kiro does not read. Kiro sends a hook's stdout to the model on
//! exit 0 at the session's start and on the prompt only; before a call it reads stdout as a JSON
//! permission decision, at the end of a turn as a JSON stop decision, and after a call and at the
//! session's end nothing at all. No channel to the person is found, so a line for the person alone is
//! not printed.

use serde_json::json;

use crate::event::Reply;
use crate::functions::{Gap, Lack};

/// Why Kiro's hooks are said to be unchecked, beside what the agent lacks (HK-D22).
pub const UNVERIFIED: &str = "Council's hooks for Kiro are built from Kiro's documentation and the code of Kiro CLI 3.8.1 (read 2026-12-02), \
and no Kiro session has run them yet: Kiro runs no turn before its sign-in, and Council has no Kiro account to sign in with";

/// What the hook prints for Kiro: plain text, one JSON object, or nothing.
pub fn render(event_name: &str, reply: &Reply) -> String {
    match event_name {
        "Stop" => reply.hold.as_deref().map_or_else(String::new, |reason| {
            format!("{}\n", json!({"decision": "block", "reason": reason}))
        }),
        "PreToolUse" => reply
            .refusal
            .as_deref()
            .filter(|why| !why.is_empty())
            .map_or_else(String::new, |why| {
                let decision = json!({"hookSpecificOutput": {
                    "permissionDecision": "deny",
                    "permissionDecisionReason": why,
                }});
                format!("{decision}\n")
            }),
        "SessionStart" | "UserPromptSubmit" if !reply.context.is_empty() => {
            format!("{}\n", reply.context)
        }
        _ => String::new(),
    }
}

/// Why the hooks that read the agent's own session record are not registered for Kiro.
const NO_RECORD_READER: &str = "the form of Kiro's own session record is not read yet, and the readers of an agent's session record are not built for it";

pub const KIRO_LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("install-status", Gap::Council, "no channel from a hook to the person in a Kiro session is found; the same problems reach the person in Council, Profile → My computers"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("kb-gate", Gap::Council, "the gate judges by the agent's own session record of knowledge calls, and the form of Kiro's record is not read yet, so the KB-first gate is not registered"),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("context", Gap::Agent, "a file's knowledge rides beside the call, and Kiro reads nothing a hook prints before a call but a permission decision, nor anything after it"),
    ("knowledge-read", Gap::Council, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    ("recall-trigger", Gap::Council, NO_RECORD_READER),
    ("deliver-to-agent", Gap::Council, NO_RECORD_READER),
];
