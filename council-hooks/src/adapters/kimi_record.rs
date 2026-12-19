//! Kimi Code's session record, as Kimi Code CLI 2.8.1 wrote it on a fake model
//! (`tests/transcripts/kimi-code/`, 2026-12-09, `knowledge/note/d8ded773737143b7bde7ea5680fdbf90`):
//! `${KIMI_CODE_HOME:-~/.kimi-code}/sessions/<folder>/<session_id>/agents/main/wire.jsonl`, named by no
//! payload, one event of the agent per line, compact JSON:
//!
//! | | wire.jsonl |
//! |---|---|
//! | written | a call and its result after the call's PreToolUse hooks ran; the previous call's result and the step's words before |
//! | compaction | `context.apply_compaction` (`context.clear` after `/clear`) |
//! | own call | a `context.append_loop_event` whose `event` is a `tool.call` named `mcp__ai-council__<tool>` |
//! | asked | the call's `args` |
//! | the call's id | `toolCallId` — the payload's `tool_call_id`, the model's own id |
//! | refused | the `tool.result` of the call with `isError`, its `output` the hook's reason as it was given |
//! | own words | a `content.part` event: a `text` part's `text`, a `think` part's `think` |
//!
//! What it does not do: read a subagent's record (`agents/<name>/`, none was recorded), or take back a
//! question `/undo` removed from the conversation (`context.undo`) — that question still counts, so the
//! gate errs open there. A failed tool is marked `isError` too; the refusal witness tells Council's
//! refusal from it by the phrase in its first line.

use std::path::Path;

use serde_json::Value;

use crate::env::Env;
use crate::kb_waiver::{contains, parse};
use crate::transcript::{Form, Outcome};

pub static KIMI_CODE: Form = Form {
    compaction,
    kb_calls,
    kb_inputs,
    result,
    any_result: None,
    located: Some(located),
    started: None,
    own_words: Some(own_words),
    called: None,
};

/// The record of `session` among the folders Kimi names after working directories: the folder's name
/// carries a hash of the directory, so the session's own name is what finds it.
fn located(env: &Env, session: &str) -> Option<String> {
    let plain = session
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_');
    if session.is_empty() || !plain {
        return None;
    }
    let home = match env.get("KIMI_CODE_HOME").filter(|home| !home.is_empty()) {
        Some(home) => home.to_owned(),
        None => format!("{}/.kimi-code", env.home()?),
    };
    let sessions = Path::new(&home).join("sessions");
    std::fs::read_dir(&sessions)
        .ok()?
        .flatten()
        .map(|folder| folder.path().join(session).join("agents/main/wire.jsonl"))
        .find(|record| record.is_file())
        .map(|record| record.display().to_string())
}

fn compaction(line: &[u8]) -> bool {
    let marks =
        contains(line, b"\"context.apply_compaction\"") || contains(line, b"\"context.clear\"");
    marks
        && matches!(
            parse(line)["type"].as_str(),
            Some("context.apply_compaction" | "context.clear")
        )
}

fn kb_calls(line: &[u8], prefix: &[u8], tools: &[&str]) -> u64 {
    kb_inputs(line, prefix, tools).len() as u64
}

/// What a `tool.call` of a knowledge tool asked: its `args`.
fn kb_inputs(line: &[u8], prefix: &[u8], tools: &[&str]) -> Vec<Value> {
    if !contains(line, b"\"tool.call\"") || !contains(line, prefix) {
        return Vec::new();
    }
    let record = parse(line);
    let Some(event) = loop_event(&record, "tool.call") else {
        return Vec::new();
    };
    let knowledge = event["name"]
        .as_str()
        .and_then(|name| name.as_bytes().strip_prefix(prefix))
        .is_some_and(|tool| tools.iter().any(|t| t.as_bytes() == tool));
    if knowledge {
        vec![event["args"].clone()]
    } else {
        Vec::new()
    }
}

/// The `tool.result` for `call`: refused when Kimi marked it an error, its output as it stands.
fn result(record: &Value, call: &str) -> Option<Outcome> {
    let event = loop_event(record, "tool.result")?;
    if event.get("toolCallId")?.as_str()? != call {
        return None;
    }
    let result = &event["result"];
    Some(Outcome {
        refused: result["isError"] == true,
        text: result["output"].as_str().unwrap_or("").to_owned(),
    })
}

/// The text or the reasoning of one `content.part`.
fn own_words(record: &Value) -> String {
    let Some(event) = loop_event(record, "content.part") else {
        return String::new();
    };
    let part = &event["part"];
    let key = match part["type"].as_str() {
        Some("text") => "text",
        Some("think") => "think",
        _ => return String::new(),
    };
    part[key].as_str().unwrap_or("").to_owned()
}

/// The event of a `context.append_loop_event` line, when it is of `kind`.
fn loop_event<'a>(record: &'a Value, kind: &str) -> Option<&'a Value> {
    if record.get("type")?.as_str()? != "context.append_loop_event" {
        return None;
    }
    let event = record.get("event")?;
    (event.get("type")?.as_str()? == kind).then_some(event)
}
