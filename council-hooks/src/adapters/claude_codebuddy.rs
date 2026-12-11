//! What the program cannot do for CodeBuddy Code, read through the Claude dialect (HK invariant 11).
//! Measured on CodeBuddy 2.188.1 on a fake model (HK-7.35, part 5, 2026-12-02; HK-7.39, 2026-12-09):
//! CodeBuddy names its session record on every event and the KB-first gate reads it
//! (`codebuddy_record`); the text a hook puts beside a call before it runs reaches nothing — only a
//! refusal does — so a file's knowledge and a recollection are queued and handed over as a refusal (the
//! profile's channels); `codebuddy -p` shows a hook's `systemMessage` to nobody and runs no SessionEnd
//! hook.

use crate::functions::{Gap, Lack};

/// A session's end, as `codebuddy -p` runs it.
const NO_SESSION_END: &str = "codebuddy -p ran no SessionEnd hook (measured on 2.188.1), so a session run that way is not seen to end; in an interactive session the hook is registered and not measured";

pub const CODEBUDDY_LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("install-status", Gap::Council, "codebuddy -p shows a hook's systemMessage to nobody (measured on 2.188.1) and the interactive session is not measured; the same problems reach the person in Council, Profile → My computers"),
    ("kb-gate:waiver", Gap::Agent, "the person cannot waive the KB-first gate for one conversation: /council-without-kb is a Claude Code command, and CodeBuddy has none Council installs, so the gate is switched off only in the hooks' configuration (kb_gate_enabled), for every conversation"),
    ("agent-telemetry:session-end", Gap::Agent, NO_SESSION_END),
    ("cleanup-dedup:session-end", Gap::Agent, NO_SESSION_END),
];
