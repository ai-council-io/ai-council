//! Junie CLI's session record, as Junie 26.11.4 (4231.2) wrote it on a fake model
//! (`tests/transcripts/junie/`, 2026-12-10, `knowledge/note/9ce2b6b2d102429daa38f08be3309bf8`):
//! `${JUNIE_HOME:-~/.junie}/sessions/<session_id>/state.json`, named by no payload — the session's own
//! id is the folder's name, and the id is `session-YYMMDD-HHMMSS-xxxx`.
//!
//! | | state.json |
//! |---|---|
//! | shape | one JSON object, no line breaks; the agent's state is a JSON **string** at `event.agentEvent.blob` |
//! | written | before the hook of a call starts; a call's own step is not in it yet, the steps before it are |
//! | own call | `lastAgentState.observations[]`, a step per element: `records[0].request` is a `ToolActionRequest` named `mcp_ai-council_<tool>` |
//! | asked | that request's `inputParams.rawJsonObject` |
//! | the call's id | `toolCallId.id` — the payload's `tool_use_id`, the model's own id |
//! | refused | `records[0].result` with `failed: true`, its `content` the hook's reason as it was given |
//! | own words | `assistantRequest.content`, and `assistantRequest.reasoning[].content[].text` |
//!
//! The other file Junie writes, `events.jsonl`, is not read: a refused call leaves no event there at
//! all, so a witness of a refusal would never find one.
//!
//! What it does not do: mark a compaction — none was recorded (the state keeps the steps it still
//! holds, so a question that falls out of it stops counting, but the reader's window number does not
//! move, and knowledge handed over before a compaction is not handed over again); read a subagent's
//! record; or see the whole of a tool's output in the record, which Junie cuts to about 11 000
//! characters.

use std::path::Path;

use serde_json::Value;

use crate::env::Env;
use crate::kb_waiver::{contains, parse};
use crate::transcript::{Form, Outcome};

pub static JUNIE_STATE: Form = Form {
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

/// `$JUNIE_HOME/sessions/<session>/state.json`; `JUNIE_HOME` is the `.junie` directory itself, and
/// without it Junie's home is the person's own. The folder's name is the session's id.
fn located(env: &Env, session: &str) -> Option<String> {
    let plain = session
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_');
    if session.is_empty() || !plain {
        return None;
    }
    let home = match env.get("JUNIE_HOME").filter(|home| !home.is_empty()) {
        Some(home) => home.to_owned(),
        None => format!("{}/.junie", env.home()?),
    };
    let record = Path::new(&home)
        .join("sessions")
        .join(session)
        .join("state.json");
    record.is_file().then(|| record.display().to_string())
}

/// No compaction of Junie's state was recorded: the probe's compression left the record with no mark
/// of its own (`compressBeforeNextTask` stayed false and no new kind of event appeared), so nothing
/// here can name a boundary. A reader's window therefore keeps its number across a compaction; the
/// gate still re-arms, because the question and the calls around it leave the record.
fn compaction(_line: &[u8]) -> bool {
    false
}

fn kb_calls(line: &[u8], prefix: &[u8], tools: &[&str]) -> u64 {
    if !contains(line, prefix) {
        return 0;
    }
    let state = state_of(&parse(line));
    observations(&state)
        .filter(|step| knowledge_call(step, prefix, tools).is_some())
        .count() as u64
}

/// What each knowledge call of the record was asked: its `inputParams.rawJsonObject`.
fn kb_inputs(line: &[u8], prefix: &[u8], tools: &[&str]) -> Vec<Value> {
    if !contains(line, prefix) {
        return Vec::new();
    }
    let state = state_of(&parse(line));
    let mut asked = Vec::new();
    for step in observations(&state) {
        asked.extend(knowledge_call(step, prefix, tools).cloned());
    }
    asked
}

/// The input of the step's own knowledge call, when its request is one of `tools`.
fn knowledge_call<'a>(step: &'a Value, prefix: &[u8], tools: &[&str]) -> Option<&'a Value> {
    let request = &step["records"][0]["request"];
    let name = request["toolCallId"]["name"].as_str()?;
    let tool = name.as_bytes().strip_prefix(prefix)?;
    tools
        .iter()
        .any(|known| known.as_bytes() == tool)
        .then(|| &request["inputParams"]["rawJsonObject"])
}

/// The result of the call the model named `call`: refused when Junie marked it failed, its content as
/// it stands.
fn result(record: &Value, call: &str) -> Option<Outcome> {
    let state = state_of(record);
    for step in observations(&state) {
        let record = &step["records"][0];
        // a step without a call of its own — the person's issue — names no id and is not the call
        let Some(id) = record["request"]["toolCallId"]["id"].as_str() else {
            continue;
        };
        if id != call {
            continue;
        }
        let result = &record["result"];
        return Some(Outcome {
            refused: result["failed"] == true,
            text: result["content"].as_str().unwrap_or("").to_owned(),
        });
    }
    None
}

/// The agent's own words of the record: its text and its reasoning, joined by a space.
fn own_words(record: &Value) -> String {
    let state = state_of(record);
    let mut said: Vec<String> = Vec::new();
    for step in observations(&state) {
        let request = &step["assistantRequest"];
        if let Some(text) = request["content"].as_str().filter(|text| !text.is_empty()) {
            said.push(text.to_owned());
        }
        for reasoning in request["reasoning"].as_array().into_iter().flatten() {
            for part in reasoning["content"].as_array().into_iter().flatten() {
                if let Some(text) = part["text"].as_str().filter(|text| !text.is_empty()) {
                    said.push(text.to_owned());
                }
            }
        }
    }
    said.join(" ")
}

/// The steps of the agent's state.
fn observations(state: &Value) -> impl Iterator<Item = &Value> {
    state["lastAgentState"]["observations"]
        .as_array()
        .into_iter()
        .flatten()
}

/// The agent's state, kept as a JSON string at `event.agentEvent.blob`, as an object; null where the
/// record holds no state.
fn state_of(record: &Value) -> Value {
    record["event"]["agentEvent"]["blob"]
        .as_str()
        .and_then(|blob| serde_json::from_str::<Value>(blob).ok())
        .unwrap_or(Value::Null)
}
