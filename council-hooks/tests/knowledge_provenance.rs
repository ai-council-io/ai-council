//! `knowledge-provenance` on the store_knowledge payload Claude Code handed the live hooks
//! (`after-store-knowledge.json`, from the parity corpus): after a write, a detached copy of the hook
//! asks Council which files the session touched since its previous write and records them on the
//! entry as a session window — `knowledge-provenance.sh`'s requests, made by the program.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::Duration;

use serde_json::{json, Value};
use support::council::Council;
use support::Sandbox;

const STORE: &str = include_str!("payloads/claude-code/after-store-knowledge.json");
const FQN: &str =
    "a5000000-0000-4000-8000-000000000005::knowledge/note/f91c829bbd0c498ea6221da65a5e9450";
const ENCODED: &str =
    "a5000000-0000-4000-8000-000000000005%3A%3Aknowledge%2Fnote%2Ff91c829bbd0c498ea6221da65a5e9450";
const CITED: &str = "GET /api/v1/telemetry/sessions/";
const PROJECT: (&str, &str) = (
    "GET /mcp/hooks/project",
    r#"{"project_id": "p-1", "matched_by": "name"}"#,
);
const FILES: (&str, &str) = (CITED, r#"{"cited_files": ["src/a.py", "src/b.py"]}"#);

fn post() -> String {
    format!("POST /api/v1/projects/p-1/knowledge/{ENCODED}/provenance ")
}

fn sandbox_for(url: &str) -> Sandbox {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    let work = sandbox.path().join("work");
    fs::create_dir_all(&work).unwrap();
    sandbox.set("CLAUDE_PROJECT_DIR", work.to_str().unwrap());
    sandbox
}

fn session(recorded: &Value) -> String {
    recorded["session_id"].as_str().unwrap().to_owned()
}

fn marker(sandbox: &Sandbox, session: &str) -> PathBuf {
    Path::new(&sandbox.var("AI_COUNCIL_STATE_ROOT"))
        .join(session)
        .join("last-knowledge-store")
}

fn store(sandbox: &Sandbox, doc: &Value) {
    let done = sandbox.hook(
        &["--agent", "claude-code", "knowledge-provenance"],
        &doc.to_string(),
    );
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    assert!(
        done.stdout.is_empty(),
        "a fire-and-forget hook prints nothing"
    );
}

fn recorded() -> Value {
    let mut doc: Value = serde_json::from_str(STORE).unwrap();
    doc["cwd"] = json!("");
    doc
}

#[test]
fn the_session_s_files_since_its_last_write_are_recorded_on_the_entry() {
    let (council, url) = Council::serve(&[PROJECT, FILES]);
    let sandbox = sandbox_for(&url);
    let doc = recorded();
    store(&sandbox, &doc);
    let asked = council.wait_for(&post()).expect("the files were recorded");
    assert_eq!(asked.auth, "Bearer aic_test");
    let body: Value = serde_json::from_str(&asked.body).unwrap();
    let wanted = json!({"cited_files": ["src/a.py", "src/b.py"], "only_if_absent": true, "basis": "session_window"});
    assert_eq!(body, wanted);
    let cited = council.wait_for(CITED).unwrap();
    let first = fs::read_to_string(marker(&sandbox, &session(&doc))).unwrap();
    let wanted = format!("{CITED}{}/cited-files?before={first} ", session(&doc));
    assert!(
        cited.line.starts_with(&wanted),
        "{} vs {wanted}",
        cited.line
    );
    assert!(
        first.len() >= 10 && first.bytes().all(|b| b.is_ascii_digit()),
        "{first:?}"
    );
}

#[test]
fn the_next_write_asks_only_for_the_window_since_the_previous_one() {
    let (council, url) = Council::serve(&[PROJECT, FILES]);
    let sandbox = sandbox_for(&url);
    let doc = recorded();
    store(&sandbox, &doc);
    council
        .wait_for(&post())
        .expect("the first write was recorded");
    let first = fs::read_to_string(marker(&sandbox, &session(&doc))).unwrap();
    thread::sleep(Duration::from_millis(1100));
    store(&sandbox, &doc);
    let deadline = std::time::Instant::now() + Duration::from_secs(10);
    let since = format!("cited-files?since={first}&before=");
    while std::time::Instant::now() < deadline {
        if council.asked().iter().any(|a| a.line.contains(&since)) {
            return;
        }
        thread::sleep(Duration::from_millis(50));
    }
    panic!("no window since {first}: {:?}", council.asked());
}

#[test]
fn files_the_writer_named_and_a_tool_that_writes_nothing_ask_nothing() {
    let (council, url) = Council::serve(&[PROJECT, FILES]);
    let sandbox = sandbox_for(&url);
    let mut named = recorded();
    named["tool_input"]["cited_files"] = json!(["docs/x.md"]);
    store(&sandbox, &named);
    let mut read = recorded();
    read["tool_name"] = json!("mcp__ai-council__get_knowledge");
    store(&sandbox, &read);
    let mut refused = recorded();
    refused["tool_response"] = json!({"result": "<knowledge_error>NOT written</knowledge_error>"});
    store(&sandbox, &refused);
    thread::sleep(Duration::from_millis(600));
    assert!(council.asked().is_empty(), "{:?}", council.asked());
    store(&sandbox, &recorded());
    assert!(
        council.wait_for(&post()).is_some(),
        "control: a plain write is recorded"
    );
}

#[test]
fn an_empty_window_records_nothing_and_says_so() {
    let (council, url) = Council::serve(&[PROJECT, (CITED, r#"{"cited_files": []}"#)]);
    let sandbox = sandbox_for(&url);
    store(&sandbox, &recorded());
    council.wait_for(CITED).expect("the window was asked for");
    let side = Path::new(&sandbox.var("AI_COUNCIL_HOOK_LOG_FILE"))
        .with_file_name("ai-council-provenance-hook.log");
    let line = support::council::wait_for_text(&side);
    assert!(
        line.ends_with(&format!(" no files in window for {FQN}\n")),
        "{line:?}"
    );
    assert!(council.asked().iter().all(|a| !a.line.starts_with("POST")));
}

#[test]
fn an_update_from_another_agent_records_the_entry_it_names() {
    // Qwen Code 0.25.0 hands the hook update_knowledge's answer as `llmContent` blocks (recorded).
    let (council, url) = Council::serve(&[PROJECT, FILES]);
    let sandbox = sandbox_for(&url);
    let mut doc: Value =
        serde_json::from_str(include_str!("payloads/qwen-code/after-mcp-write.json")).unwrap();
    doc["cwd"] = json!("");
    let done = sandbox.hook(
        &["--agent", "qwen-code", "knowledge-provenance"],
        &doc.to_string(),
    );
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    let entry = "a1000000-0000-4000-8000-000000000001%3A%3Aknowledge%2Fnote%2F0138bab0387e4b1b99697c017e6ae1a4";
    let wanted = format!("POST /api/v1/projects/p-1/knowledge/{entry}/provenance ");
    assert!(council.wait_for(&wanted).is_some(), "{:?}", council.asked());
}

#[test]
fn a_write_recorded_as_a_revision_of_the_writer_s_branch_cites_the_revision() {
    // An edit from another branch answers with the revision it wrote (ADR-233): the files are that text's.
    let (council, url) = Council::serve(&[PROJECT, FILES]);
    let sandbox = sandbox_for(&url);
    let mut doc = recorded();
    let receipt = format!(
        "<knowledge_updated fqn=\"{FQN}\" revision=\"{FQN}@3\" content_hash=\"h\">\n  \"a title\" updated.\n</knowledge_updated>\n<similar fqn=\"p::knowledge/note/other\"/>"
    );
    doc["tool_name"] = json!("mcp__ai-council__update_knowledge");
    doc["tool_response"] = json!(json!({ "result": receipt }).to_string());
    store(&sandbox, &doc);
    let wanted = format!("POST /api/v1/projects/p-1/knowledge/{ENCODED}@3/provenance ");
    assert!(council.wait_for(&wanted).is_some(), "{:?}", council.asked());
    assert!(
        council.asked().iter().all(|a| !a.line.starts_with(&post())),
        "the entry's head is not cited: {:?}",
        council.asked()
    );
}
