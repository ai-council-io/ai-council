//! What the program cannot do for Junie CLI, read through the Claude dialect (HK invariant 11).
//! Measured on Junie 26.11.4 (4231.2) on a fake model (HK-7.35, part 9, 2026-12-02; HK-7.41,
//! 2026-12-10): Junie names no session record in its payload, and its record is read by the form of
//! `junie_record` — `$JUNIE_HOME/sessions/<session_id>/state.json`; everything else a hook says reaches
//! the model or the person as in Claude Code.

use crate::functions::{Gap, Lack};

pub const JUNIE_LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it can read"),
    ("kb-gate:waiver", Gap::Agent, "the person cannot waive the KB-first gate for one conversation: /council-without-kb is a Claude Code command, and Junie has none Council installs, so the gate is switched off only in the hooks' configuration (kb_gate_enabled), for every conversation"),
    (
        "deliver-to-agent", Gap::Agent,
        "Junie hands a refused call's reason to the model whole only up to 65 536 bytes of a hook's stdout — the JSON around the reason included — and the text beside a call carries 60 000 (measured on 26.11.4, HK-7.41, 2026-12-10), so a refusal is no wider than the channel Council already writes to: a file's context is rendered to fit beside the call, and nothing waits in a queue",
    ),
];
