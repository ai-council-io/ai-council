//! CodeBuddy Code's session record, as CodeBuddy 2.188.1 wrote it on a fake model
//! (`tests/transcripts/codebuddy/`, 2026-12-09, `knowledge/note/da8ffc87ec17422eb800e453eb949645`):
//! `~/.codebuddy/projects/<directory, / as ->/<session>.jsonl`, named by `transcript_path` on every
//! event, one item per line, compact JSON. Its items are the Responses API's, at the top of the line:
//!
//! | | session.jsonl |
//! |---|---|
//! | written | before the call's hooks run: a call is the record's last `function_call` when its PreToolUse starts |
//! | compaction | a `message` of the user whose `providerData.isSummary` is true |
//! | own call | `function_call` named `mcp__ai-council__<tool>`, or `DeferExecuteTool` naming it in `arguments.toolName` |
//! | asked | `arguments` — of a deferred call its `params`, the payload's `tool_input` of the inner call |
//! | the call's id | `callId` — the payload's `tool_use_id`, the model's own id |
//! | refused | `function_call_result` with `status: incomplete`, "Error: PreToolUse:<tool> hook blocked this tool call: <reason>" |
//! | own words | `output_text` of an assistant `message`, `reasoning_text` of a `reasoning` item |
//!
//! What it does not do: read a subagent's record (none was recorded), or count the reasoning CodeBuddy
//! copies into `providerData.reasoning` of the call — it is the same words as the `reasoning` item.

use serde_json::Value;

use crate::kb_waiver::{contains, parse};
use crate::transcript::{Form, Outcome};

pub static CODEBUDDY: Form = Form {
    compaction,
    kb_calls,
    kb_inputs,
    result,
    any_result: None,
    located: None,
    started: None,
    own_words: Some(own_words),
    called: None,
};

/// The tool through which CodeBuddy calls an MCP tool it found with `ToolSearch`.
const DEFERRED: &str = "DeferExecuteTool";

/// What CodeBuddy hands the model for a call a PreToolUse hook refused, before the tool's name.
const REFUSED: &str = "Error: PreToolUse:";
/// What follows the tool's name, before the hook's reason.
const BLOCKED: &str = " hook blocked this tool call: ";

fn compaction(line: &[u8]) -> bool {
    contains(line, b"\"isSummary\"") && parse(line)["providerData"]["isSummary"] == true
}

fn kb_calls(line: &[u8], prefix: &[u8], tools: &[&str]) -> u64 {
    kb_inputs(line, prefix, tools).len() as u64
}

/// What a `function_call` asked a knowledge tool: its `arguments`, or a deferred call's `params`.
fn kb_inputs(line: &[u8], prefix: &[u8], tools: &[&str]) -> Vec<Value> {
    if !contains(line, b"\"function_call\"") || !contains(line, prefix) {
        return Vec::new();
    }
    let record = parse(line);
    if record["type"] != "function_call" {
        return Vec::new();
    }
    let arguments = match record["arguments"].as_str() {
        Some(text) => serde_json::from_str(text).unwrap_or_else(|_| Value::from(text)),
        None => record["arguments"].clone(),
    };
    let (name, asked) = match record["name"].as_str() {
        Some(DEFERRED) => (
            arguments["toolName"].as_str().unwrap_or("").to_owned(),
            arguments["params"].clone(),
        ),
        Some(name) => (name.to_owned(), arguments),
        None => return Vec::new(),
    };
    let knowledge = name
        .as_bytes()
        .strip_prefix(prefix)
        .is_some_and(|tool| tools.iter().any(|t| t.as_bytes() == tool));
    if knowledge {
        vec![asked]
    } else {
        Vec::new()
    }
}

/// The `function_call_result` for `call`: refused when incomplete and in CodeBuddy's refusal words,
/// the text past them.
fn result(record: &Value, call: &str) -> Option<Outcome> {
    if record.get("type")?.as_str()? != "function_call_result" {
        return None;
    }
    if record.get("callId")?.as_str()? != call {
        return None;
    }
    let text = record
        .pointer("/output/text")
        .and_then(Value::as_str)
        .unwrap_or("");
    let reason = (record["status"] == "incomplete")
        .then(|| text.strip_prefix(REFUSED))
        .flatten()
        .and_then(|rest| rest.split_once(BLOCKED))
        .map(|(_, reason)| reason);
    Some(Outcome {
        refused: reason.is_some(),
        text: reason.unwrap_or(text).to_owned(),
    })
}

/// The text of an assistant `message`, or the reasoning of a `reasoning` item.
fn own_words(record: &Value) -> String {
    let (parts, kind) = match record["type"].as_str() {
        Some("message") if record["role"] == "assistant" => (&record["content"], "output_text"),
        Some("reasoning") => (&record["rawContent"], "reasoning_text"),
        _ => return String::new(),
    };
    parts
        .as_array()
        .into_iter()
        .flatten()
        .filter(|part| part["type"] == kind)
        .filter_map(|part| part["text"].as_str())
        .filter(|text| !text.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}
