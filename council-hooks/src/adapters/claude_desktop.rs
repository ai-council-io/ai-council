//! Claude Desktop's side of the Claude dialect: the profile Cowork's sessions are read by, and why
//! none of it is checked live.
//!
//! The payload is Claude Code's by construction — Cowork loads a plugin's `hooks/hooks.json` in
//! Claude Code's engine, and the plugin's commands name this agent (`--agent claude-desktop`) — and
//! the artifact itself was read by Claude Code 2.1.341 on 2026-10-12 with `claude plugin validate`.
//! What was never recorded, and never will be: a Cowork session's own payload, the place its hook
//! command runs (the session is a Linux VM on the machine, and in the cloud by default), and what
//! reaches the model there. The owner's Anthropic access is gone for good (HK-D26, 2026-12-10), so
//! the profile is Claude Code's forms said to be unchecked rather than measured.

use super::claude_clients::CLAUDE_CODE_CLIENT;
use super::claude_gates::CLAUDE_CODE_GATE;
use super::claude_profiles::{Answer, Profile, Use};
use super::claude_transcripts::CLAUDE_CODE;
use crate::channel::{Channel, Channels};

/// Why Claude Desktop's hooks are said to be unchecked, beside what the agent lacks (HK-D26).
pub(super) const UNVERIFIED: &str =
    "Council's hooks for Claude Desktop are a plugin in Claude Code's \
form — read by Claude Code itself, but no Cowork session has ever run them (2026-12-10): where the \
session's hook command runs and what reaches its model are Anthropic's documentation only";

/// Claude Desktop, read as Claude Code reads a plugin's hooks: the same tools, fields, answer forms
/// and channels, minus the import of `~/.claude/settings.json`, which Cowork never reads.
pub(super) const fn desktop() -> Profile {
    Profile {
        agent: "claude-desktop",
        tools: &[
            ("Bash", Use::Shell),
            ("Write", Use::Write),
            ("Edit", Use::Write),
            ("MultiEdit", Use::Write),
            ("Read", Use::Read),
        ],
        path_field: "file_path",
        dir_field: "cwd",
        result_at: &["tool_response"],
        answer: Answer::Claude,
        turn_field: "prompt_id",
        call_field: "tool_use_id",
        prompt_repeats: false,
        held_prompt: None,
        // Claude Code's channels: the refusal and the text beside a call as measured there
        // (knowledge/note/f722c0bae1304452bf1002dc2aa2b858); Cowork's own width is not measured.
        channels: Some(Channels {
            beside: Channel::chars(8_000),
            wide: Some(Channel::chars(180_000)),
            hold: None,
        }),
        gate: Some(&CLAUDE_CODE_GATE),
        transcript: Some(&CLAUDE_CODE),
        client: Some(CLAUDE_CODE_CLIENT),
        imported_by: &[],
        imported_by_payload: false,
        unverified: Some(UNVERIFIED),
        failure_refuses: false,
    }
}
