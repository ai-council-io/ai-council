//! `council-hooks --agent factory-droid knowledge-read` on Factory Droid's own recorded PostToolUse
//! payload of a Council call (`tests/payloads/factory-droid/after-mcp.json`, 1.25.0): Droid names the
//! tool `ai-council___<tool>` and hands its answer in `tool_response` as a string. The answer text is
//! Council's own form of a `get_knowledge` answer (`tests/kb_marker.rs`). What the read handed over
//! whole is held in the reader's window, for the next file context to send as `held`.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::adapters::factory_record::FACTORY_DROID;
use council_hooks::{delivery_key, window};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

const PAYLOAD: &str = include_str!("payloads/factory-droid/after-mcp.json");
const SESSION: &str = "s-droid-read";
const ANSWER: &str = r#"<knowledge_entry fqn="p::knowledge/note/x" content_hash="h1"><content>a</content></knowledge_entry>"#;

/// A sandbox with Droid's record of the session, as Droid names it on every event.
fn sandbox() -> (Sandbox, PathBuf) {
    let sandbox = Sandbox::new();
    let record = sandbox
        .path()
        .join(".factory/sessions/-work-cwd")
        .join(format!("{SESSION}.jsonl"));
    fs::create_dir_all(record.parent().unwrap()).unwrap();
    fs::write(&record, "{\"type\":\"session_start\"}\n").unwrap();
    (sandbox, record)
}

fn read(sandbox: &Sandbox, record: &Path, tool: &str) {
    let mut payload: Value = serde_json::from_str(PAYLOAD).unwrap();
    payload["session_id"] = json!(SESSION);
    payload["transcript_path"] = json!(record.display().to_string());
    payload["tool_name"] = json!(tool);
    payload["tool_input"] = json!({"fqn": "knowledge/note/x"});
    payload["tool_response"] = json!(ANSWER);
    let output = sandbox.hook(
        &["--agent", "factory-droid", "knowledge-read"],
        &payload.to_string(),
    );
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    assert!(stdout(&output).is_empty(), "{output:?}");
}

fn whole_reads(sandbox: &Sandbox, record: &Path) -> String {
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let path = record.display().to_string();
    let own = window::Transcript {
        path: &path,
        mark: Some(FACTORY_DROID.compaction),
    };
    let window = window::window_dir(&root, SESSION, "", own).unwrap();
    fs::read_to_string(window.join("knowledge-whole")).unwrap_or_default()
}

#[test]
fn a_whole_read_through_droid_s_name_for_the_tool_is_held_in_the_reader_s_window() {
    let (sandbox, record) = sandbox();
    read(&sandbox, &record, "ai-council___get_knowledge");
    let key = delivery_key::delivery_key("p::knowledge/note/x", "h1");
    let whole = whole_reads(&sandbox, &record);
    assert!(
        whole.split_whitespace().any(|field| field == key),
        "the entry read whole is held: {whole:?}"
    );
}

#[test]
fn another_server_s_tool_of_the_same_name_is_not_council_s_read() {
    let (sandbox, record) = sandbox();
    read(&sandbox, &record, "other___get_knowledge");
    assert!(whole_reads(&sandbox, &record).is_empty());
}
