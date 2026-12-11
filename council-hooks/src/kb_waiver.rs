//! Has the PERSON waived the KB-first gate for this conversation (`/council-without-kb`, ADR-177)?
//! Answered by the conversation's own record: Claude Code's transcript (`kb_gate_waiver.py`,
//! 16a1ad7c, ported rule for rule — HK-3.2), or Codex's rollout (`codex`, measured on 0.175.0).
//!
//! Claude Code: the command, as the client writes it (measured on 2.1.283): a `user` record whose
//! content is a STRING carrying `<command-name>/council-without-kb</command-name>`, not `isMeta`, not
//! `isSidechain`, with no `origin` or a human one; or a `queued_command` attachment with a human
//! `origin` whose prompt is the command. Nothing the agent produces has either shape, and the agent
//! cannot run the command (`disable-model-invocation`). The waiver ends at the first knowledge-base
//! call that SUCCEEDS after it; a failed one keeps it; a later command waives again.
//!
//! Codex: `codex exec "/council-without-kb"` writes that text as a `response_item` message from the
//! user (measured on 0.175.0), and `council-without-kb` sent as ordinary words is recorded the same
//! way — Codex's window accepts no custom slash command (`$CODEX_HOME/prompts` is not expanded, and
//! the window answers "Unrecognized command"; measured 2026-12-11), so the words without the slash
//! are the form that works in both the window and `exec`. A knowledge-base call is a
//! `function_call` under the server's namespace with its answer a `function_call_output` of the
//! same `call_id`. The waiver ends at the first answer: the rollout does not say whether an MCP call
//! succeeded — an `isError` answer is recorded as plain text (measured 2026-12-11) — so a call that
//! reached the base counts as having asked it.
//!
//! What it does not do: defend the transcript (an agent that appends to it can forge a record, as
//! it can touch the gate's markers); check that the base is down — that is the person's call;
//! reach past this conversation; read a client that writes a typed command in another shape (then
//! nothing is waived). A record the Python could not walk — a `message` that is not an object, a
//! `content` that is a number — ended it with an exception and the answer "not waived"; so does it
//! here.

use std::collections::HashSet;
use std::path::Path;

use serde_json::Value;

pub const COMMAND: &str = "/council-without-kb";
/// The same words without the slash: Codex's window refuses a custom slash command, so this is the
/// form that works there (its rollout records either as the person's own message).
const COMMAND_WORDS: &str = "council-without-kb";
const PREFIX: &str = "mcp__ai-council__";

/// Whether the waiver stands at the end of the transcript, for these knowledge-base tool names.
pub fn waived(transcript: &Path, kb_tools: &[&str]) -> bool {
    let Ok(bytes) = std::fs::read(transcript) else {
        return false;
    };
    let mut walk = Walk::default();
    for raw in bytes.split_inclusive(|b| *b == b'\n') {
        if walk.line(raw, kb_tools).is_none() {
            return false;
        }
    }
    walk.in_force
}

/// Whether the waiver stands at the end of Codex's rollout, for these knowledge-base tool names
/// (the bare names: `list_knowledge`; the record keeps the server's namespace apart).
pub fn codex(transcript: &Path, kb_tools: &[&str]) -> bool {
    let Ok(bytes) = std::fs::read(transcript) else {
        return false;
    };
    let mut rollout = Rollout::default();
    for raw in bytes.split_inclusive(|b| *b == b'\n') {
        rollout.line(raw, kb_tools);
    }
    rollout.in_force
}

/// Codex's rollout, read line by line: the person's command, and the knowledge-base calls after it
/// with their answers. Each answer ends the waiver — the record does not say whether it succeeded.
#[derive(Default)]
struct Rollout {
    in_force: bool,
    /// Knowledge-base calls after the waiver whose answer is not in yet.
    pending: HashSet<String>,
}

impl Rollout {
    fn line(&mut self, raw: &[u8], kb: &[&str]) {
        if !self.in_force {
            if contains(raw, COMMAND_WORDS.as_bytes()) && waiver_message(&parse(raw)) {
                self.in_force = true;
                self.pending.clear();
            }
            return;
        }
        if contains(raw, b"\"function_call\"") {
            self.call(&parse(raw), kb);
        } else if contains(raw, b"\"function_call_output\"") {
            self.answer(&parse(raw));
        }
    }

    fn call(&mut self, record: &Value, kb: &[&str]) {
        let item = record.get("payload").unwrap_or(&Value::Null);
        if record.get("type").and_then(Value::as_str) != Some("response_item")
            || item.get("type").and_then(Value::as_str) != Some("function_call")
        {
            return;
        }
        let name = item.get("name").and_then(Value::as_str).unwrap_or_default();
        if !kb.contains(&name) {
            return;
        }
        self.pending
            .insert(py_str(item.get("call_id").unwrap_or(&Value::Null)));
    }

    fn answer(&mut self, record: &Value) {
        let item = record.get("payload").unwrap_or(&Value::Null);
        if record.get("type").and_then(Value::as_str) != Some("response_item")
            || item.get("type").and_then(Value::as_str) != Some("function_call_output")
        {
            return;
        }
        let call = py_str(item.get("call_id").unwrap_or(&Value::Null));
        if self.pending.remove(&call) {
            self.in_force = false;
            self.pending.clear();
        }
    }
}

/// The person's own message: a `response_item` message from the user whose text is the command.
fn waiver_message(record: &Value) -> bool {
    let item = record.get("payload").unwrap_or(&Value::Null);
    if record.get("type").and_then(Value::as_str) != Some("response_item")
        || item.get("type").and_then(Value::as_str) != Some("message")
        || item.get("role").and_then(Value::as_str) != Some("user")
    {
        return false;
    }
    let text = item
        .get("content")
        .and_then(Value::as_array)
        .map(|parts| {
            parts
                .iter()
                .filter_map(|part| part.get("text").and_then(Value::as_str))
                .collect::<Vec<_>>()
                .join("\n")
        })
        .unwrap_or_default();
    let text = text.trim();
    text == COMMAND
        || text == COMMAND_WORDS
        || text.starts_with(&format!("{COMMAND} "))
        || text.starts_with(&format!("{COMMAND_WORDS} "))
}

#[derive(Default)]
struct Walk {
    in_force: bool,
    /// Knowledge-base calls after the waiver whose result is not in yet.
    pending: HashSet<String>,
}

impl Walk {
    /// `None` where the Python raised.
    fn line(&mut self, raw: &[u8], kb: &[&str]) -> Option<()> {
        if contains(raw, COMMAND.as_bytes()) && is_waiver(&parse(raw)) {
            self.in_force = true;
            self.pending.clear();
            return Some(());
        }
        if !self.in_force {
            return Some(());
        }
        if contains(raw, PREFIX.as_bytes()) && contains(raw, b"\"tool_use\"") {
            self.calls(&parse(raw), kb)?;
        }
        let answered = self.pending.iter().any(|p| contains(raw, p.as_bytes()));
        if !self.pending.is_empty() && contains(raw, b"\"tool_result\"") && answered {
            self.results(&parse(raw))?;
        }
        Some(())
    }

    fn calls(&mut self, record: &Value, kb: &[&str]) -> Option<()> {
        if record.get("type").and_then(Value::as_str) != Some("assistant") {
            return Some(());
        }
        for block in blocks(record)? {
            if block.get("type").and_then(Value::as_str) != Some("tool_use") {
                continue;
            }
            let name = block.get("name").map_or_else(String::new, py_str);
            if name
                .strip_prefix(PREFIX)
                .is_some_and(|bare| kb.contains(&bare))
            {
                self.pending
                    .insert(py_str(block.get("id").unwrap_or(&Value::Null)));
            }
        }
        Some(())
    }

    fn results(&mut self, record: &Value) -> Option<()> {
        for block in blocks(record)? {
            if block.get("type").and_then(Value::as_str) != Some("tool_result") {
                continue;
            }
            let call = py_str(block.get("tool_use_id").unwrap_or(&Value::Null));
            if !self.pending.remove(&call) {
                continue;
            }
            if block.get("is_error") != Some(&Value::Bool(true)) {
                self.in_force = false;
                self.pending.clear();
                break;
            }
        }
        Some(())
    }
}

fn is_waiver(record: &Value) -> bool {
    match record.get("type").and_then(Value::as_str) {
        Some("user") => {
            let refused = truthy(record.get("isMeta"))
                || truthy(record.get("isSidechain"))
                || !human_origin(record.get("origin"));
            let content = record.get("message").and_then(|m| m.get("content"));
            !refused
                && content
                    .and_then(Value::as_str)
                    .is_some_and(|c| c.contains(&tag()))
        }
        Some("attachment") => queued_command(record.get("attachment")),
        _ => false,
    }
}

fn queued_command(attachment: Option<&Value>) -> bool {
    let Some(attachment) = attachment.filter(|a| a.is_object()) else {
        return false;
    };
    if attachment.get("type").and_then(Value::as_str) != Some("queued_command") {
        return false;
    }
    let origin = attachment.get("origin").filter(|o| o.is_object());
    if origin.is_none() || !human_origin(origin) {
        return false;
    }
    let prompt = attachment
        .get("prompt")
        .filter(|p| truthy(Some(p)))
        .map_or_else(String::new, py_str);
    let prompt = prompt.trim();
    prompt == COMMAND || prompt.starts_with(&format!("{COMMAND} "))
}

fn tag() -> String {
    format!("<command-name>{COMMAND}</command-name>")
}

/// No origin (print mode) or a human one; anything else — a peer, a notification — is not.
fn human_origin(origin: Option<&Value>) -> bool {
    match origin {
        None | Some(Value::Null) => true,
        Some(o) => o.get("kind").and_then(Value::as_str) == Some("human"),
    }
}

/// The blocks of `(record.get("message") or {}).get("content") or []` that are objects; `None`
/// where Python raises (a truthy message that is not an object, a content it cannot iterate).
pub(crate) fn blocks(record: &Value) -> Option<Vec<&Value>> {
    let message = record.get("message").filter(|m| truthy(Some(m)));
    let content = match message {
        None => None,
        Some(m) if m.is_object() => m.get("content").filter(|c| truthy(Some(c))),
        Some(_) => return None,
    };
    match content {
        None | Some(Value::String(_)) | Some(Value::Object(_)) => Some(Vec::new()),
        Some(Value::Array(items)) => Some(items.iter().filter(|b| b.is_object()).collect()),
        Some(_) => None,
    }
}

/// One record as a JSON object; an empty one for a line that is not.
pub(crate) fn parse(raw: &[u8]) -> Value {
    serde_json::from_slice::<Value>(raw.trim_ascii())
        .ok()
        .filter(Value::is_object)
        .unwrap_or(Value::Object(Default::default()))
}

pub(crate) fn contains(haystack: &[u8], needle: &[u8]) -> bool {
    !needle.is_empty() && haystack.windows(needle.len()).any(|w| w == needle)
}

/// Python truthiness of an optional JSON value.
pub(crate) fn truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

/// `str(x)` for the scalars a record holds; arrays and objects as JSON.
pub(crate) fn py_str(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Bool(true) => "True".to_owned(),
        Value::Bool(false) => "False".to_owned(),
        Value::Null => "None".to_owned(),
        other => other.to_string(),
    }
}
