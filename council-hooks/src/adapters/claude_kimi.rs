//! Kimi Code's side of the Claude dialect: the form of an answer Kimi reads and what the program cannot
//! do for it (HK invariant 11). Measured on Kimi Code CLI 2.8.1 on a fake model and read in its own
//! code (`agent-core-v2/src/features/externalHooks`, HK-7.35, part 8, 2026-12-02).
//!
//! What it does not do: print anything Kimi does not read. Kimi hands the model a hook's plain stdout
//! on the prompt only — the person sees it too; before a call and at the end of a turn it reads only
//! `hookSpecificOutput`'s permission decision, and a `deny` there refuses the call or holds the turn;
//! at the session's start, after a call and at the session's end it reads nothing. `decision: block`
//! and `additionalContext` are read nowhere, and no channel reaches the person alone, so a line for
//! the person is not printed. What other agents get beside a call — knowledge about a file, recall — is
//! queued and handed over as the refusal of a later call (the profile's channels, HK-7.40).

use serde_json::json;

use crate::event::Reply;
use crate::functions::{Gap, Lack};

/// What the hook prints for Kimi: plain text, one permission decision, or nothing.
pub fn render(event_name: &str, reply: &Reply) -> String {
    let denied = match event_name {
        "Stop" => reply.hold.as_deref(),
        "PreToolUse" => reply.refusal.as_deref(),
        "UserPromptSubmit" if !reply.context.is_empty() => {
            return format!("{}\n", reply.context);
        }
        _ => None,
    };
    denied
        .filter(|why| !why.is_empty())
        .map_or_else(String::new, |why| {
            let decision = json!({"hookSpecificOutput": {
                "permissionDecision": "deny",
                "permissionDecisionReason": why,
            }});
            format!("{decision}\n")
        })
}

/// What a hook after a call sees of the call's answer.
const CUT_ANSWER: &str = "Kimi hands a hook only the first 2 000 characters of a call's answer (2.8.1), so an entry a long write names past them is not seen written";

/// A session's end, as `kimi -p` runs it.
const NO_SESSION_END: &str = "kimi -p ran no SessionEnd hook (measured on 2.8.1), so a session run that way is not seen to end; in Kimi's window the hook is registered and not measured";

pub const KIMI_LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("install-status", Gap::Agent, "Kimi reads nothing a hook prints at the session's start (measured on 2.8.1), so the line would reach no one; the same problems reach the person in Council, Profile → My computers"),
    ("kb-gate:waiver", Gap::Agent, "the person cannot waive the KB-first gate for one conversation: /council-without-kb is a Claude Code command, and Kimi has none Council installs, so the gate is switched off only in the hooks' configuration (kb_gate_enabled), for every conversation"),
    ("knowledge-read:long-answers", Gap::Agent, "Kimi hands a hook only the first 2 000 characters of a call's answer (2.8.1), so an entry a long read hands over past them is not recorded as read whole, and a file's knowledge sends it again"),
    ("knowledge-tree:long-answers", Gap::Agent, CUT_ANSWER),
    ("knowledge-provenance:long-answers", Gap::Agent, CUT_ANSWER),
    ("completion-check:print-mode", Gap::Agent, "kimi -p ends its session as soon as the turn ends and cancels the held turn's reason Kimi queued (measured on 2.8.1), so the checklist reaches the model in Kimi's window only"),
    ("agent-telemetry:session-end", Gap::Agent, NO_SESSION_END),
    ("cleanup-dedup:session-end", Gap::Agent, NO_SESSION_END),
];
