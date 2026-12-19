//! Factory Droid's session record, as Droid 1.25.0 wrote it on a fake model
//! (`tests/transcripts/factory-droid/`, 2026-12-09, `knowledge/note/87a94b00d17b41c5b383622f0e2de3b1`):
//! `~/.factory/sessions/<directory, / as ->/<session>.jsonl`, named by `transcript_path` on every event,
//! one record per line, compact JSON. Its messages are Claude Code's blocks under a record of their own:
//!
//! | | session.jsonl |
//! |---|---|
//! | written | before the call's hooks run: a call is the record's last `tool_use` when its PreToolUse starts |
//! | compaction | a `compaction_state` record |
//! | own call | `type: message`, `message.role: assistant`, a `tool_use` block named `<server>___<tool>` |
//! | asked | that block's `input` — the payload's `tool_input`, byte for byte |
//! | the call's id | the block's `id`; the payload names none, so it is read from here (`called`) |
//! | refused | `tool_result` with `is_error`, the text "Error: <reason>" (a refusal or exit 2) |
//! | own words | `text` blocks of that assistant message |
//!
//! What it does not do: read a subagent's record or a parallel call's (none was recorded); tell apart
//! two calls of one tool with one input in flight at once — the latest is taken.

use serde_json::Value;

use crate::kb_waiver::{contains, parse};
use crate::recall_count;
use crate::transcript::{Form, Outcome};

pub static FACTORY_DROID: Form = Form {
    compaction,
    kb_calls,
    kb_inputs,
    result,
    any_result: None,
    located: None,
    started: None,
    own_words: Some(own_words),
    called: Some(called),
};

/// What Droid hands the model for a call a PreToolUse hook refused, before the hook's reason.
const REFUSED: &str = "Error: ";

fn compaction(line: &[u8]) -> bool {
    contains(line, b"\"compaction_state\"") && parse(line)["type"] == "compaction_state"
}

/// The record's message when it is the agent's own turn.
fn assistant(record: &Value) -> Option<&Value> {
    let message = record.get("message")?;
    (record["type"] == "message" && message["role"] == "assistant").then_some(message)
}

fn blocks<'a>(message: &'a Value, kind: &'a str) -> impl Iterator<Item = &'a Value> + 'a {
    message["content"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(move |block| block["type"] == kind)
}

fn kb_calls(line: &[u8], prefix: &[u8], tools: &[&str]) -> u64 {
    kb_inputs(line, prefix, tools).len() as u64
}

/// The `input` of each `tool_use` block of the agent's own turn that calls a knowledge tool.
fn kb_inputs(line: &[u8], prefix: &[u8], tools: &[&str]) -> Vec<Value> {
    if !contains(line, b"\"tool_use\"") || !contains(line, prefix) {
        return Vec::new();
    }
    let record = parse(line);
    let Some(message) = assistant(&record) else {
        return Vec::new();
    };
    blocks(message, "tool_use")
        .filter(|block| {
            block["name"]
                .as_str()
                .and_then(|name| name.as_bytes().strip_prefix(prefix))
                .is_some_and(|tool| tools.iter().any(|t| t.as_bytes() == tool))
        })
        .map(|block| block["input"].clone())
        .collect()
}

/// The `tool_result` block for `call`: refused when it is an error, the text past Droid's words.
fn result(record: &Value, call: &str) -> Option<Outcome> {
    if record.get("type")?.as_str()? != "message" {
        return None;
    }
    let block = blocks(record.get("message")?, "tool_result")
        .find(|block| block["tool_use_id"].as_str() == Some(call))?;
    let text = crate::refusal::text_of(block);
    let refused = block["is_error"] == true;
    Some(Outcome {
        refused,
        text: match text.strip_prefix(REFUSED) {
            Some(reason) if refused => reason.to_owned(),
            _ => text,
        },
    })
}

/// The `text` and `thinking` blocks of the agent's own turn, read as Claude Code's are read.
fn own_words(record: &Value) -> String {
    if assistant(record).is_none() {
        return String::new();
    }
    let mut turn = record.clone();
    turn["type"] = Value::from("assistant");
    recall_count::own_words(&turn)
}

/// The id of the `tool_use` block of the agent's own turn that calls `tool` with `input`.
fn called(line: &[u8], tool: &str, input: &Value) -> Option<String> {
    if !contains(line, b"\"tool_use\"") || !contains(line, tool.as_bytes()) {
        return None;
    }
    let record = parse(line);
    let message = assistant(&record)?;
    blocks(message, "tool_use")
        .filter(|block| block["name"].as_str() == Some(tool) && &block["input"] == input)
        .last()
        .and_then(|block| block["id"].as_str())
        .map(str::to_owned)
}
