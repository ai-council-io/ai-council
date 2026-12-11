//! Who else calls the hooks registered for Claude Code. Cursor and Grok Build import them and are
//! known by their payload's own keys (HK-0.4); Devin and Trae import them with a payload that looks
//! like Claude Code's, and are known by the nearest agent process above the hook. A hook a foreign
//! caller starts steps aside; an agent's own Council hooks come with its adapter.
//!
//! What it does not do: read the process tree on Windows — there nothing is found by process, and
//! the hook acts for Devin and Trae as for Claude Code.

use serde_json::Value;

use crate::event::ForeignCaller;
use crate::json::field;
use crate::process::{self, ClientProcess, Importer};

/// Devin and Trae run the hooks of Claude Code's settings with a payload whose fields, on an event
/// without a tool, are Claude Code's own (the field list in Devin CLI 3000.15.14's binary), so the
/// process above the hook tells them apart. Devin CLI is a binary named `devin`; Trae's name is the
/// application's (knowledge/note/6b4ee9c7ffb44c6c88762785273689c6).
pub(super) const CLAUDE_CODE_IMPORTERS: &[Importer] = &[
    Importer {
        agent: "devin",
        name_contains: "devin",
    },
    Importer {
        agent: "trae",
        name_contains: "trae",
    },
];

/// How far up the tree an importer is looked for: the agent itself, a shell it handed the command
/// to, and one more. Claude Code starts a hook with no shell (HK-D7): its own process is the parent,
/// so on Claude Code's hot path one process is read.
const IMPORTER_DEPTH: usize = 3;

const CURSOR_KEYS: [&str; 3] = ["cursor_version", "conversation_id", "generation_id"];
const GROK_KEYS: [&str; 3] = ["hookEventName", "sessionId", "workspaceRoot"];

/// A cheap scan of the text first, then the parsed fields decide: a prompt that merely MENTIONS
/// `"sessionId"` carries no such field and is not another agent's payload.
pub(super) fn foreign_caller(text: &str, payload: &Value) -> Option<ForeignCaller> {
    if !mentions_a_foreign_key(text) {
        return None;
    }
    let present = |keys: &[&'static str]| -> Vec<&'static str> {
        keys.iter()
            .copied()
            .filter(|key| !field(payload, key).is_empty())
            .collect()
    };
    let (cursor, grok) = (present(&CURSOR_KEYS), present(&GROK_KEYS));
    let agent = match (cursor.is_empty(), grok.is_empty()) {
        (false, _) => "cursor",
        (true, false) => "grok-build",
        (true, true) => return None,
    };
    Some(ForeignCaller {
        agent,
        markers: [cursor, grok].concat().join(","),
        event: field(payload, "hook_event_name"),
    })
}

/// The nearest agent above the hook, when it is one that imports this agent's registrations: the
/// client itself — by name, or by the pid it declares to its hooks — ends the search, so Claude Code
/// started from Devin's terminal is still Claude Code. Where the process table has no answer
/// (Windows), nothing is found and the hook acts as it always did.
pub(super) fn imported(
    client: Option<ClientProcess>,
    importers: &[Importer],
    payload: &Value,
) -> Option<ForeignCaller> {
    if importers.is_empty() {
        return None;
    }
    let client = client?;
    let declared: Option<u32> = client
        .pid_var
        .and_then(|var| std::env::var(var).ok())
        .and_then(|v| v.parse().ok());
    for (pid, name) in process::ancestors().take(IMPORTER_DEPTH) {
        let lower = name.to_lowercase();
        if declared == Some(pid) || client.runs_as(pid, &lower) {
            return None;
        }
        let importer = importers
            .iter()
            .find(|importer| lower.contains(importer.name_contains));
        if let Some(importer) = importer {
            return Some(ForeignCaller {
                agent: importer.agent,
                markers: format!("process={name}"),
                event: field(payload, "hook_event_name"),
            });
        }
    }
    None
}

fn mentions_a_foreign_key(text: &str) -> bool {
    CURSOR_KEYS
        .iter()
        .chain(GROK_KEYS.iter())
        .any(|key| text.contains(&format!("\"{key}\"")))
}
