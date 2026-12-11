//! What the program cannot do for Factory Droid, read through the Claude dialect (HK invariant 11).
//! Measured on Droid 1.25.0 on a fake model (HK-7.35, 2026-12-02; HK-7.38, 2026-12-09): Droid names its
//! session record on every event and the KB-first gate reads it (`factory_record`); the text a hook puts
//! beside a call before it runs reaches nothing in Droid — only a refusal does — so a file's knowledge
//! and a recollection are queued and handed over as a refusal (the profile's channels).

use crate::functions::{Gap, Lack};

pub const FACTORY_LACKS: &[Lack] = &[
    ("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),
    ("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("kb-gate:waiver", Gap::Agent, "the person cannot waive the KB-first gate for one conversation: /council-without-kb is a Claude Code command, and Droid has none Council installs, so the gate is switched off only in the hooks' configuration (kb_gate_enabled), for every conversation"),
];
