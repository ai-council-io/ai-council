//! GitHub Copilot CLI's session record, as Copilot 1.0.118 wrote it on a fake model
//! (`tests/transcripts/copilot-cli/`, 2026-12-03, `knowledge/note/b82d44ddbfe7440f8119f1a95c489033`):
//! `${COPILOT_HOME:-~/.copilot}/session-state/<session>/events.jsonl`, one event per line, compact JSON.
//!
//! | | events.jsonl |
//! |---|---|
//! | where | named on Stop only (`transcript_path`); found by the session's id otherwise |
//! | written | late: a call's own start lands 30–42 ms after its PreToolUse hook started |
//! | compaction | `session.compaction_complete` with `success: true` |
//! | own call | `tool.execution_start`, `toolName` `<server>-<tool>` |
//! | asked | its `arguments`, an object |
//! | refused | `tool.execution_complete`, `error.code: denied`, the message "Denied by preToolUse hook: …" |
//! | own words | `assistant.message`: `reasoningText` (absent without reasoning) and `content` (`""` for a call alone), one line per turn of the model, written before its call's start |
//!
//! The model's request (`assistant.message.toolRequests`) names the same call again and is not
//! counted: one call, one line. Own words were recorded 2026-12-04 (`events-said.jsonl`).
//!
//! What it does not do: read a subagent's record (none was recorded); count a history truncation
//! (`session.truncation`) as a new window — when Copilot truncates instead of compacting is not
//! measured.

use serde_json::Value;

use crate::env::Env;
use crate::kb_waiver::{contains, parse};
use crate::transcript::{Form, Outcome};

pub static COPILOT_CLI: Form = Form {
    compaction,
    kb_calls,
    kb_inputs,
    result,
    any_result: None,
    located: Some(located),
    started: Some(started),
    own_words: Some(own_words),
    called: None,
};

/// What Copilot hands the model for a call a PreToolUse hook refused, before the hook's reason.
const REFUSED: &str = "Denied by preToolUse hook: ";

fn compaction(line: &[u8]) -> bool {
    if !contains(line, b"\"session.compaction_complete\"") {
        return false;
    }
    let record = parse(line);
    record["type"] == "session.compaction_complete" && record["data"]["success"] == true
}

fn kb_calls(line: &[u8], prefix: &[u8], tools: &[&str]) -> u64 {
    kb_inputs(line, prefix, tools).len() as u64
}

/// The `arguments` of a `tool.execution_start` that calls a knowledge tool.
fn kb_inputs(line: &[u8], prefix: &[u8], tools: &[&str]) -> Vec<Value> {
    if !contains(line, b"\"tool.execution_start\"") || !contains(line, prefix) {
        return Vec::new();
    }
    let record = parse(line);
    let data = &record["data"];
    let name = data["toolName"].as_str().unwrap_or("");
    let asked = name
        .as_bytes()
        .strip_prefix(prefix)
        .is_some_and(|tool| tools.iter().any(|t| t.as_bytes() == tool));
    if record["type"] != "tool.execution_start" || !asked {
        return Vec::new();
    }
    vec![data["arguments"].clone()]
}

/// The `tool.execution_complete` of `call`: refused when a hook denied it, the text past Copilot's words.
fn result(record: &Value, call: &str) -> Option<Outcome> {
    let data = record.get("data")?;
    if record.get("type")?.as_str()? != "tool.execution_complete"
        || data.get("toolCallId")?.as_str()? != call
    {
        return None;
    }
    if data["error"]["code"] == "denied" {
        let message = data["error"]["message"].as_str().unwrap_or("");
        return Some(Outcome {
            refused: true,
            text: message.strip_prefix(REFUSED).unwrap_or(message).to_owned(),
        });
    }
    let text = data["result"]["content"]
        .as_str()
        .or_else(|| data["error"]["message"].as_str())
        .unwrap_or("")
        .to_owned();
    Some(Outcome {
        refused: false,
        text,
    })
}

/// The reasoning and the text of an `assistant.message`, the non-empty ones joined by a space; `""` for
/// a message that only calls a tool (`content: ""`, no `reasoningText`) and for any other record.
fn own_words(record: &Value) -> String {
    if record["type"] != "assistant.message" {
        return String::new();
    }
    let data = &record["data"];
    let said: Vec<&str> = [&data["reasoningText"], &data["content"]]
        .into_iter()
        .filter_map(Value::as_str)
        .filter(|text| !text.is_empty())
        .collect();
    said.join(" ")
}

/// `${COPILOT_HOME:-~/.copilot}/session-state/<session>/events.jsonl`; `None` for an id that is not a
/// plain name, which could lead the path out of Copilot's directory.
fn located(env: &Env, session: &str) -> Option<String> {
    let plain = session
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_');
    if session.is_empty() || !plain {
        return None;
    }
    let home = match env.get("COPILOT_HOME").filter(|home| !home.is_empty()) {
        Some(home) => home.to_owned(),
        None => format!("{}/.copilot", env.home()?),
    };
    Some(format!("{home}/session-state/{session}/events.jsonl"))
}

/// The `tool.execution_start` of `call`, which Copilot writes before the call's PreToolUse hook runs.
fn started(line: &[u8], call: &str) -> bool {
    contains(line, b"\"type\":\"tool.execution_start\"")
        && contains(line, format!("\"toolCallId\":\"{call}\"").as_bytes())
}
