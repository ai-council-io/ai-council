//! Trae's side of the Claude dialect (Trae and Trae CN): the forms of an answer its documentation names,
//! what the program cannot do for it (HK invariant 11), and why none of it is checked live. Built from
//! TRAE's "Hook configuration reference" (updated 2026-11-06) and the field and struct names of the
//! agent Trae 3.6.24 carries (HK-7.35, decision HK-D23): Trae runs no turn before its sign-in, so no
//! payload of it is recorded (`tests/payloads/trae/README.md`).
//!
//! What it does not do: print anything the documentation does not name. Plain stdout reaches the model
//! at the session's start and on the prompt; `hookSpecificOutput.additionalContext` beside and after a
//! call; a refusal is the permission decision `deny`, a held turn `decision: block` whose reason is the
//! agent's next query. No channel to the person alone is documented, so a line for the person is not
//! printed (Claude Code's `systemMessage` is left out).

use serde_json::{json, Value};

use super::claude_profiles::{Answer, Profile, Use};
use crate::event::Reply;
use crate::functions::{Gap, Lack};

/// Why Trae's hooks are said to be unchecked, beside what the agent lacks (HK-D23).
pub const UNVERIFIED: &str = "Council's hooks for Trae are built from TRAE's hook documentation and the code of Trae 3.6.24 (read 2026-12-02), \
and no Trae session has run them yet: Trae runs no turn before its sign-in, and Council has no Trae account to sign in with";

/// What the hook prints for Trae: plain text, one JSON object, or nothing.
pub fn render(event_name: &str, reply: &Reply) -> String {
    let refusal = reply.refusal.as_deref().filter(|why| !why.is_empty());
    match event_name {
        "Stop" => reply.hold.as_deref().map_or_else(String::new, |reason| {
            format!("{}\n", json!({"decision": "block", "reason": reason}))
        }),
        "SessionStart" | "UserPromptSubmit" if !reply.context.is_empty() => {
            format!("{}\n", reply.context)
        }
        "PreToolUse" | "PostToolUse" if !reply.context.is_empty() || refusal.is_some() => {
            let mut specific = json!({"hookEventName": event_name});
            if !reply.context.is_empty() {
                specific["additionalContext"] = Value::from(reply.context.as_str());
            }
            if let Some(why) = refusal.filter(|_| event_name == "PreToolUse") {
                specific["permissionDecision"] = Value::from("deny");
                specific["permissionDecisionReason"] = Value::from(why);
            }
            format!("{}\n", json!({"hookSpecificOutput": specific}))
        }
        _ => String::new(),
    }
}

/// Why the hooks that read the agent's own session record are not registered for Trae.
const NO_RECORD_READER: &str = "Trae's documentation names no session record of the agent's, and no payload carries its path, so the readers of an agent's session record have nothing to read";

/// A session's end, which Trae does not raise.
const NO_SESSION_END: &str = "Trae has no session-end event (its documented events are SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, Stop and Notification), so a session's end is not seen";

pub const TRAE_LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("session-marker", Gap::Council, "Council does not register its MCP server in Trae: where Trae keeps its servers is documented as its settings screen only, so there is no bridge to publish the session for"),
    ("install-status", Gap::Council, "no channel from a hook to the person in a Trae session is documented; the same problems reach the person in Council, Profile → My computers"),
    ("kb-gate", Gap::Council, "the gate judges by the agent's own session record of knowledge calls, and Trae documents none, so the KB-first gate is not registered"),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("context", Gap::Council, "a file's knowledge rides beside the call before it runs, which Trae documents (additionalContext), but how much of that text reaches the model is not documented and no Trae session has run it, so it is not registered until it is measured"),
    ("knowledge-read", Gap::Council, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    ("recall-trigger", Gap::Council, NO_RECORD_READER),
    ("deliver-to-agent", Gap::Council, NO_RECORD_READER),
    ("agent-telemetry:session-end", Gap::Agent, NO_SESSION_END),
    ("cleanup-dedup:session-end", Gap::Agent, NO_SESSION_END),
];

/// Trae and Trae CN, one app for two markets, from TRAE's hook documentation and the code of Trae
/// 3.6.24 (HK-D23): the standardized tool names, `file_path` as the agent's parameter structs name it,
/// `tool_response` an object whose text is read whole.
pub(super) const fn profile(agent: &'static str) -> Profile {
    Profile {
        agent,
        tools: &[
            ("RunCommand", Use::Shell),
            ("Write", Use::Write),
            ("Edit", Use::Write),
            ("Read", Use::Read),
        ],
        path_field: "file_path",
        dir_field: "cwd",
        result_at: &["tool_response"],
        answer: Answer::ModelOnly,
        // No field names a turn in the documented payloads.
        turn_field: "turn_id",
        call_field: "tool_use_id",
        prompt_repeats: false,
        held_prompt: None,
        channels: None,
        gate: None,
        transcript: None,
        client: None,
        imported_by: &[],
        imported_by_payload: false,
        unverified: Some(super::claude_trae::UNVERIFIED),
        failure_refuses: false,
    }
}
