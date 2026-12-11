//! `council-hooks --agent copilot-cli knowledge-read` on GitHub Copilot CLI's own recorded
//! PostToolUse payload of a Council call (`tests/payloads/copilot-cli/after-mcp-kb.json`, 1.0.118):
//! Copilot names the tool `ai-council-<tool>` and hands its answer in
//! `tool_result.text_result_for_llm`. The answer text is Council's own form of a `get_knowledge`
//! answer (`tests/kb_marker.rs`). What the read handed over whole is held in the reader's window,
//! for the next file context to send as `held`.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::adapters::copilot_record::COPILOT_CLI;
use council_hooks::{delivery_key, window};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

const PAYLOAD: &str = include_str!("payloads/copilot-cli/after-mcp-kb.json");
const SESSION: &str = "s-copilot-read";

/// A sandbox whose Copilot record already holds the call's start, so the hook does not wait for it.
fn sandbox() -> (Sandbox, PathBuf) {
    let mut sandbox = Sandbox::new();
    let copilot = sandbox.path().join("copilot");
    let record = copilot.join(format!("session-state/{SESSION}/events.jsonl"));
    fs::create_dir_all(record.parent().unwrap()).unwrap();
    fs::write(
        &record,
        "{\"type\":\"tool.execution_start\",\"data\":{\"toolCallId\":\"call_1\",\"toolName\":\"ai-council-get_knowledge\"}}\n",
    )
    .unwrap();
    sandbox.set("COPILOT_HOME", &copilot.display().to_string());
    (sandbox, record)
}

fn read(sandbox: &Sandbox, tool: &str, answer: &str) {
    let mut payload: Value = serde_json::from_str(PAYLOAD).unwrap();
    payload["session_id"] = json!(SESSION);
    payload["tool_name"] = json!(tool);
    payload["tool_result"]["text_result_for_llm"] = json!(answer);
    let output = sandbox.hook(
        &["--agent", "copilot-cli", "knowledge-read"],
        &payload.to_string(),
    );
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    assert!(stdout(&output).is_empty(), "{output:?}");
}

fn window_of(sandbox: &Sandbox, record: &Path) -> PathBuf {
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let path = record.display().to_string();
    let own = window::Transcript {
        path: &path,
        mark: Some(COPILOT_CLI.compaction),
    };
    window::window_dir(&root, SESSION, "", own).unwrap()
}

#[test]
fn a_whole_read_through_copilot_s_name_for_the_tool_is_held_in_the_reader_s_window() {
    let (sandbox, record) = sandbox();
    read(
        &sandbox,
        "ai-council-get_knowledge",
        r#"<knowledge_entry fqn="p::knowledge/note/x" content_hash="h1"><content>a</content></knowledge_entry>"#,
    );
    let whole = fs::read_to_string(window_of(&sandbox, &record).join("knowledge-whole"))
        .unwrap_or_default();
    let key = delivery_key::delivery_key("p::knowledge/note/x", "h1");
    assert!(
        whole.split_whitespace().any(|field| field == key),
        "the entry read whole is held: {whole:?}"
    );
}

#[test]
fn another_server_s_tool_of_the_same_name_is_not_council_s_read() {
    let (sandbox, record) = sandbox();
    read(
        &sandbox,
        "other-get_knowledge",
        r#"<knowledge_entry fqn="p::knowledge/note/x" content_hash="h1"><content>a</content></knowledge_entry>"#,
    );
    assert!(!window_of(&sandbox, &record)
        .join("knowledge-whole")
        .exists());
}
