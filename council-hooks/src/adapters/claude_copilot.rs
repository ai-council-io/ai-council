//! GitHub Copilot CLI's side of the Claude dialect: the form of an answer that reaches its model, and
//! what the program cannot do for it (HK invariant 11). Measured on Copilot CLI 1.0.118 on a fake
//! model (HK-7.35, 2026-12-02): a top-level `additionalContext` reaches the model from the prompt,
//! the session's start and both tool events, where Claude Code's plain stdout on the prompt reaches
//! nothing; a refusal rides in a top-level `permissionDecision`; a held turn's reason in Claude
//! Code's `decision: block`.
//!
//! What it does not do: say anything to the person. No channel from a hook to the person in
//! `copilot -p` is measured, so a line meant for the person alone is not printed, where it could
//! only reach the model.

use serde_json::{json, Map, Value};

use crate::event::Reply;
use crate::functions::{Gap, Lack};

/// What the hook prints for Copilot: one JSON object, or nothing when there is nothing for the model.
pub fn render(event_name: &str, reply: &Reply) -> String {
    if event_name == "Stop" {
        return reply.hold.as_deref().map_or_else(String::new, |reason| {
            format!("{}\n", json!({"decision": "block", "reason": reason}))
        });
    }
    let mut out = Map::new();
    if !reply.context.is_empty() {
        out.insert("additionalContext".to_owned(), json!(reply.context));
    }
    let refusal = reply.refusal.as_deref().filter(|why| !why.is_empty());
    if let Some(why) = refusal.filter(|_| event_name == "PreToolUse") {
        out.insert("permissionDecision".to_owned(), json!("deny"));
        out.insert("permissionDecisionReason".to_owned(), json!(why));
    }
    if out.is_empty() {
        return String::new();
    }
    format!("{}\n", Value::Object(out))
}

pub const COPILOT_LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("install-status", Gap::Council, "no channel from a hook to the person in a Copilot CLI session is measured; the same problems reach the person in Council, Profile → My computers"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("kb-gate:waiver", Gap::Agent, "the person cannot waive the KB-first gate for one conversation: /council-without-kb is a Claude Code command, and Copilot CLI has none Council installs, so the gate is switched off only in the hooks' configuration (kb_gate_enabled), for every conversation"),
];
