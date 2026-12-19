//! The session records of the three agents the Claude dialect reads, as each wrote them
//! (`tests/transcripts/<agent>/`; Claude Code since the bash hooks, Codex 0.169.0 and Qwen Code 0.25.0
//! recorded 2026-11-27 — `knowledge/note/25772a560c844e75988872e0fd76bf60`):
//!
//! | | Claude Code | Codex (rollout) | Qwen Code (`chats/<session>.jsonl`) |
//! |---|---|---|---|
//! | compaction | `"subtype":"compact_boundary"` | a `compacted` record | `"subtype":"chat_compression"` |
//! | own call | `assistant`, `"name":"<tool>"` | `response_item` `function_call`, `namespace` + bare `name` | `assistant`, a `functionCall` part — `tool_call` with `args.name` when deferred |
//! | asked | the `input` of that `tool_use` block | `arguments`, a JSON text | `args`, or `args.arguments` of a `tool_call` |
//! | refused | `tool_result` with `is_error` | `function_call_output` or `custom_tool_call_output` reading "Command blocked by PreToolUse hook: …" | `functionResponse` with `response.error`, `errorType: execution_denied` |
//! | own words | `text` and `thinking` blocks | a `reasoning` item's `reasoning_text` (or `summary_text`) and an assistant `message` (`output_text`) | a part's `text`, `thought: true` or not |
//!
//! Every line is matched on bytes first and parsed only when it can hold what is asked: a record
//! grows to gigabytes, and the window is scanned on every hook call.
//!
//! The own words of Codex and Qwen Code were recorded 2026-12-10 (`tests/transcripts/codex/rollout-said.jsonl`,
//! `qwen-code/chat-said.jsonl`, HK-7.42): a model that answers reasoning, text and a call in one turn. Both
//! write the current turn before the PreToolUse hook of its call, and both write the reasoning in clear.
//!
//! What it does not do: read Claude Code's subagent records any differently (they share the form);
//! read a Codex or Qwen subagent — none was recorded.

use serde_json::Value;

use crate::kb_waiver::{contains, parse};
use crate::recall_count::own_words;
use crate::transcript::{Form, Outcome};

pub static CLAUDE_CODE: Form = Form {
    compaction: claude_code_compaction,
    kb_calls: claude_code_kb_calls,
    kb_inputs: claude_code_kb_inputs,
    result: claude_code_result,
    any_result: Some(claude_code_any_result),
    located: None,
    started: None,
    own_words: Some(own_words),
    called: None,
};

pub static CODEX: Form = Form {
    compaction: codex_compaction,
    kb_calls: codex_kb_calls,
    kb_inputs: codex_kb_inputs,
    result: codex_result,
    any_result: Some(codex_any_result),
    located: None,
    started: None,
    own_words: Some(codex_own_words),
    called: None,
};

pub static QWEN_CODE: Form = Form {
    compaction: qwen_compaction,
    kb_calls: qwen_kb_calls,
    kb_inputs: qwen_kb_inputs,
    result: qwen_result,
    any_result: Some(qwen_any_result),
    located: None,
    started: None,
    own_words: Some(qwen_own_words),
    called: None,
};

const SPACE: fn(&u8) -> bool = |b| matches!(b, b' ' | b'\t' | b'\x0b' | b'\x0c' | b'\r');

/// `"<key>"`, optional blanks, `:`, optional blanks, then `value` (quoted) — `_HOOK_COMPACT_MARK`'s
/// shape, so a mark quoted inside a JSON string (`\"subtype\"`) is never one.
fn keyed(line: &[u8], key: &[u8], value: &[u8]) -> bool {
    (0..line.len()).any(|at| {
        let Some(rest) = line[at..].strip_prefix(key) else {
            return false;
        };
        let rest = &rest[rest.iter().take_while(|b| SPACE(b)).count()..];
        let Some(rest) = rest.strip_prefix(b":") else {
            return false;
        };
        rest[rest.iter().take_while(|b| SPACE(b)).count()..].starts_with(value)
    })
}

fn claude_code_compaction(line: &[u8]) -> bool {
    keyed(line, b"\"subtype\"", b"\"compact_boundary\"")
}

/// The knowledge calls of one line, counted only when the line is a record of the agent's own
/// turn (`type: "assistant"`). Claude Code also writes snapshots of each request it sends the
/// model (`api-request-shape`, `api-request-blob`, a `prompt_snapshot` attachment), which carry
/// every tool's DEFINITION and whole messages: a knowledge tool named there is no question asked
/// (`knowledge/note/6b507fa117124786ac251e08a0e38c4c`). Parsed only after the cheap match.
fn claude_code_kb_calls(line: &[u8], prefix: &[u8], tools: &[&str]) -> u64 {
    let found = named_calls(line, prefix, tools);
    if found > 0 && record_type(line) == Some("assistant".to_owned()) {
        found
    } else {
        0
    }
}

/// The `input` of each `tool_use` block of an `assistant` record that calls a knowledge tool.
fn claude_code_kb_inputs(line: &[u8], prefix: &[u8], tools: &[&str]) -> Vec<Value> {
    let record = parse(line);
    if record["type"] != "assistant" {
        return Vec::new();
    }
    let is_kb = kb_name(prefix, tools);
    record["message"]["content"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|block| block["type"] == "tool_use")
        .filter(|block| is_kb(block["name"].as_str().unwrap_or("")))
        .map(|block| block["input"].clone())
        .collect()
}

/// Whether a full tool name is `<prefix><tool>` for one of `tools`.
fn kb_name<'a>(prefix: &'a [u8], tools: &'a [&str]) -> impl Fn(&str) -> bool + 'a {
    move |name| {
        name.as_bytes()
            .strip_prefix(prefix)
            .is_some_and(|tool| tools.iter().any(|t| t.as_bytes() == tool))
    }
}

fn record_type(line: &[u8]) -> Option<String> {
    parse(line)
        .get("type")
        .and_then(Value::as_str)
        .map(str::to_owned)
}

/// `grep -oE '"name"[[:space:]]*:[[:space:]]*"<prefix>(<tools>)"'`: the matches in one line,
/// leftmost first, none overlapping.
fn named_calls(line: &[u8], prefix: &[u8], tools: &[&str]) -> u64 {
    let (mut found, mut at) = (0, 0);
    while let Some(i) = find(&line[at..], b"\"name\"") {
        let start = at + i;
        match call_end(line, start + 6, prefix, tools) {
            Some(end) => {
                found += 1;
                at = end;
            }
            None => at = start + 1,
        }
    }
    found
}

/// Where a match that began with `"name"` ends, from just after it; `None` if it is no KB call.
fn call_end(line: &[u8], mut at: usize, prefix: &[u8], tools: &[&str]) -> Option<usize> {
    while line.get(at).is_some_and(SPACE) {
        at += 1;
    }
    at += usize::from(line.get(at) == Some(&b':'));
    if line.get(at - 1) != Some(&b':') {
        return None;
    }
    while line.get(at).is_some_and(SPACE) {
        at += 1;
    }
    let rest = line.get(at..)?.strip_prefix(b"\"")?.strip_prefix(prefix)?;
    let tool = tools
        .iter()
        .find(|t| rest.starts_with(t.as_bytes()) && rest.get(t.len()) == Some(&b'"'))?;
    Some(at + 1 + prefix.len() + tool.len() + 1)
}

fn find(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack.windows(needle.len()).position(|w| w == needle)
}

/// The `tool_result` block for `call` in a `user` record; refused is `is_error`, and the text keeps
/// the client's own prefix (`PreToolUse:<Tool> hook error:`), which `refusal::carrier` steps over.
fn claude_code_result(record: &Value, call: &str) -> Option<Outcome> {
    if record.get("type")?.as_str()? != "user" {
        return None;
    }
    let block = record
        .get("message")?
        .get("content")?
        .as_array()?
        .iter()
        .find(|block| {
            block.get("type").and_then(Value::as_str) == Some("tool_result")
                && block.get("tool_use_id").and_then(Value::as_str) == Some(call)
        })?;
    Some(Outcome {
        refused: block.get("is_error") == Some(&Value::Bool(true)),
        text: crate::refusal::text_of(block),
    })
}

/// The text of any `tool_result` the record carries, without asking whose call it answers: a receipt
/// may be recorded under a later call than the one refused (`refusal::words_witness`).
fn claude_code_any_result(record: &Value) -> Option<Outcome> {
    if record.get("type")?.as_str()? != "user" {
        return None;
    }
    let block = record
        .get("message")?
        .get("content")?
        .as_array()?
        .iter()
        .find(|block| block.get("type").and_then(Value::as_str) == Some("tool_result"))?;
    Some(Outcome {
        refused: block.get("is_error") == Some(&Value::Bool(true)),
        text: crate::refusal::text_of(block),
    })
}

/// The `text` of each non-empty part of a JSON array of parts; `[]` for anything else.
fn texts(parts: &Value) -> Vec<&str> {
    parts
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|part| part["text"].as_str())
        .filter(|text| !text.is_empty())
        .collect()
}

/// The agent's own words in a rollout: an assistant `message` (its `output_text` content) and a
/// `reasoning` item — its `reasoning_text` content, or its `summary_text` summary when the content is
/// absent, because the two are one piece of the agent's reasoning and a summary condenses what the
/// content already says (measured on 0.175.0, HK-7.42; Codex records both in clear with a provider of
/// the person's own). `""` for the person's message, a call, a tool's output and a compaction's summary.
fn codex_own_words(record: &Value) -> String {
    let item = &record["payload"];
    let said: Vec<&str> = match item["type"].as_str() {
        Some("message") if item["role"] == "assistant" => texts(&item["content"]),
        Some("reasoning") => {
            let content = texts(&item["content"]);
            let summary = texts(&item["summary"]);
            if content.is_empty() {
                summary
            } else {
                content
            }
        }
        _ => Vec::new(),
    };
    said.join(" ")
}

fn codex_compaction(line: &[u8]) -> bool {
    contains(line, b"\"compacted\"") && record_type(line).as_deref() == Some("compacted")
}

/// A `function_call` item: Codex hands an MCP tool to the model under its server's namespace and
/// records the two apart (`namespace: mcp__ai_council`, `name: list_knowledge`); the hook payload
/// joins them (`mcp__ai_council__list_knowledge`), and so does this.
fn codex_kb_calls(line: &[u8], prefix: &[u8], tools: &[&str]) -> u64 {
    codex_kb_inputs(line, prefix, tools).len() as u64
}

/// The call's `arguments` — a JSON text Codex records as a string; a text that does not parse is
/// kept as it stands.
fn codex_kb_inputs(line: &[u8], prefix: &[u8], tools: &[&str]) -> Vec<Value> {
    if !contains(line, b"\"function_call\"") {
        return Vec::new();
    }
    let record = parse(line);
    let item = &record["payload"];
    if record["type"] != "response_item" || item["type"] != "function_call" {
        return Vec::new();
    }
    let name = item["name"].as_str().unwrap_or("");
    let full = match item["namespace"].as_str().filter(|ns| !ns.is_empty()) {
        Some(namespace) => format!("{namespace}__{name}"),
        None => name.to_owned(),
    };
    if !kb_name(prefix, tools)(&full) {
        return Vec::new();
    }
    let arguments = item["arguments"].as_str().unwrap_or("");
    vec![serde_json::from_str(arguments).unwrap_or_else(|_| Value::from(arguments))]
}

/// What Codex hands the model for a call a PreToolUse hook refused, before the hook's reason.
const CODEX_REFUSED: &str = "Command blocked by PreToolUse hook: ";

/// The output item for `call`: a function's (the shell, an MCP tool) or a custom tool's (`apply_patch`).
fn codex_result(record: &Value, call: &str) -> Option<Outcome> {
    let item = record.get("payload")?;
    if item.get("call_id")?.as_str()? != call {
        return None;
    }
    codex_outcome(record)
}

/// The same output item, whichever call it names — Codex 0.177.1 hands a refusal back under the
/// cell's later `wait` call, not the refused one (`refusal::words_witness`).
fn codex_any_result(record: &Value) -> Option<Outcome> {
    codex_outcome(record)
}

/// What an output item of a Codex rollout says, or `None` for a record that is not one.
fn codex_outcome(record: &Value) -> Option<Outcome> {
    let item = record.get("payload")?;
    let kind = item.get("type")?.as_str()?;
    let output_item = matches!(kind, "function_call_output" | "custom_tool_call_output");
    if record.get("type")?.as_str()? != "response_item" || !output_item {
        return None;
    }
    let text = match item.get("output") {
        Some(Value::String(text)) => text.clone(),
        Some(Value::Array(parts)) => parts
            .iter()
            .filter_map(|part| part.get("text").and_then(Value::as_str))
            .collect(),
        _ => String::new(),
    };
    Some(match text.strip_prefix(CODEX_REFUSED) {
        Some(reason) => Outcome {
            refused: true,
            text: reason.to_owned(),
        },
        None => Outcome {
            refused: false,
            text,
        },
    })
}

fn qwen_compaction(line: &[u8]) -> bool {
    keyed(line, b"\"subtype\"", b"\"chat_compression\"")
}

/// `functionCall` parts of an `assistant` record: the tool by its name, or — when Qwen deferred it —
/// `tool_call` naming it in `args.name`. A `tool_search` that loads the tool calls nothing.
fn qwen_kb_calls(line: &[u8], prefix: &[u8], tools: &[&str]) -> u64 {
    qwen_kb_inputs(line, prefix, tools).len() as u64
}

/// A direct call's `args`; a deferred one's `args.arguments`.
fn qwen_kb_inputs(line: &[u8], prefix: &[u8], tools: &[&str]) -> Vec<Value> {
    if !contains(line, b"\"functionCall\"") || !contains(line, prefix) {
        return Vec::new();
    }
    let record = parse(line);
    if record["type"] != "assistant" {
        return Vec::new();
    }
    let is_kb = kb_name(prefix, tools);
    parts(&record)
        .filter_map(|part| part.get("functionCall"))
        .filter_map(|call| {
            let name = call["name"].as_str().unwrap_or("");
            if is_kb(name) {
                return Some(call["args"].clone());
            }
            let deferred =
                name == "tool_call" && is_kb(call["args"]["name"].as_str().unwrap_or(""));
            deferred.then(|| call["args"]["arguments"].clone())
        })
        .collect()
}

fn parts(record: &Value) -> impl Iterator<Item = &Value> {
    record["message"]["parts"].as_array().into_iter().flatten()
}

/// The agent's own words in a chat record: the `text` parts of an `assistant` record, its reasoning
/// included (`thought: true`, recorded in clear — measured on 0.25.0, HK-7.42). `""` for the person's
/// message, an `assistant` record's `functionCall` part and a tool's answer.
fn qwen_own_words(record: &Value) -> String {
    if record["type"] != "assistant" {
        return String::new();
    }
    parts(record)
        .filter_map(|part| part["text"].as_str())
        .filter(|text| !text.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

/// The `functionResponse` for `call` in a `tool_result` record. Qwen records the model's own call id
/// (`call_N`, the payload's `tool_call_id`), not the hook's `tool_use_id`.
fn qwen_result(record: &Value, call: &str) -> Option<Outcome> {
    if record.get("type")?.as_str()? != "tool_result" {
        return None;
    }
    let response = parts(record)
        .filter_map(|part| part.get("functionResponse"))
        .find(|response| response["id"].as_str() == Some(call))?;
    Some(qwen_outcome(record, response))
}

/// The text of any result the record carries, without asking whose call it answers (`words_witness`).
fn qwen_any_result(record: &Value) -> Option<Outcome> {
    if record.get("type")?.as_str()? != "tool_result" {
        return None;
    }
    let response = parts(record)
        .filter_map(|part| part.get("functionResponse"))
        .next()?;
    Some(qwen_outcome(record, response))
}

/// What one `functionResponse` of a Qwen `tool_result` says.
fn qwen_outcome(record: &Value, response: &Value) -> Outcome {
    let refused = record["toolCallResult"]["errorType"].as_str() == Some("execution_denied");
    let answer = &response["response"];
    let text = answer["error"]
        .as_str()
        .or_else(|| answer["output"].as_str())
        .unwrap_or("")
        .to_owned();
    Outcome { refused, text }
}
