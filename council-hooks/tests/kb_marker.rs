//! `council-hooks kb-marker` and `council-hooks knowledge-read` — the two hooks after a knowledge-base
//! read, on the real PostToolUse payload of the parity corpus
//! (`tests/payloads/claude-code/after-get-knowledge.json`) with its tool, answer and session swapped.
//! `kb-marker` opens the KB-first gate in the agent's window; `knowledge-read` records what the tool
//! handed over whole, for the next file context to send as `held`.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::{delivery_key, project, window};
use serde_json::{json, Value};
use support::Sandbox;

const PAYLOAD: &str = include_str!("payloads/claude-code/after-get-knowledge.json");
const PROJECT: &str = "p-marker";

struct Stand {
    sandbox: Sandbox,
    checkout: PathBuf,
    root: PathBuf,
}

/// A checkout holding `council-hooks/src/lib.rs`, known to Council as `PROJECT` from a cached
/// resolution, so no hook asks the network.
fn stand() -> Stand {
    let mut sandbox = Sandbox::new();
    let checkout = sandbox.path().join("ai_council");
    fs::create_dir_all(checkout.join("council-hooks/src")).unwrap();
    fs::write(checkout.join("council-hooks/src/lib.rs"), "").unwrap();
    sandbox.set("CLAUDE_PROJECT_DIR", &checkout.display().to_string());
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let cache = project::resolution_file(&root, &checkout, "ai_council");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(&cache, PROJECT).unwrap();
    Stand {
        sandbox,
        checkout,
        root,
    }
}

fn payload(stand: &Stand, session: &str, agent: Option<&str>, tool: &str, answer: &str) -> String {
    let mut payload: Value = serde_json::from_str(PAYLOAD).unwrap();
    payload["session_id"] = json!(session);
    payload["cwd"] = json!(stand.checkout.display().to_string());
    payload["transcript_path"] = json!("");
    payload["tool_name"] = json!(format!("mcp__ai-council__{tool}"));
    payload["tool_response"] = json!(json!({ "result": answer }).to_string());
    if let Some(agent) = agent {
        payload["agent_id"] = json!(agent);
    }
    payload.to_string()
}

fn run(stand: &Stand, agent: &str, hook: &str, stdin: &str) {
    let output = stand.sandbox.hook(&["--agent", agent, hook], stdin);
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    assert!(output.stdout.is_empty(), "{output:?}");
}

fn agent_dir(stand: &Stand, session: &str, agent: &str) -> PathBuf {
    window::agent_dir(&stand.root, session, agent).unwrap()
}

fn window_of(stand: &Stand, session: &str, agent: &str) -> PathBuf {
    window::window_dir(&stand.root, session, agent, support::claude_code("")).unwrap()
}

fn marker(window: &Path, territory: &str) -> PathBuf {
    let suffix = if territory.is_empty() {
        String::new()
    } else {
        format!("-{}", territory.replace('/', "_"))
    };
    window.join(format!("kb-ok-{PROJECT}{suffix}"))
}

#[test]
fn a_knowledge_call_opens_the_window_the_refused_territory_and_ends_the_refusals() {
    let stand = stand();
    let dir = window_of(&stand, "s-1", "");
    fs::write(dir.join(format!("kb-pending-{PROJECT}")), "council-hooks\n").unwrap();
    fs::create_dir_all(dir.join(format!("kb-denials-{PROJECT}/owed/call"))).unwrap();
    run(
        &stand,
        "claude-code",
        "kb-marker",
        &payload(&stand, "s-1", None, "list_knowledge", "<knowledge/>"),
    );
    let window = window_of(&stand, "s-1", "");
    assert!(marker(&window, "").is_file());
    assert!(marker(&window, "council-hooks").is_file());
    assert!(!dir.join(format!("kb-pending-{PROJECT}")).exists());
    assert!(!dir.join(format!("kb-denials-{PROJECT}")).exists());
}

#[test]
fn a_council_write_answer_resets_the_budget_without_opening_a_place() {
    let stand = stand();
    let window = window_of(&stand, "s-write", "");
    let budget = window.join(format!("kb-denials-{PROJECT}"));
    for kind in ["confirmed", "unconfirmed", "owed"] {
        fs::create_dir_all(budget.join(kind).join("call")).unwrap();
    }
    let table: Value = serde_json::from_str(include_str!("../hook-registrations.json")).unwrap();
    let rows = table["claude-code"].as_array().unwrap();
    let row = rows.iter().find(|row| row["hook"] == "kb-marker").unwrap();
    let matcher = regex_lite::Regex::new(row["matcher"].as_str().unwrap()).unwrap();
    for tool in ["store_knowledge", "update_knowledge", "list_projects"] {
        assert!(matcher.is_match(&format!("mcp__ai-council__{tool}")));
    }
    let write = "store_knowledge";
    let failed = payload(
        &stand,
        "s-write",
        None,
        write,
        "Error executing tool store_knowledge",
    );
    run(&stand, "claude-code", "kb-marker", &failed);
    assert!(budget.is_dir());

    let saved = payload(&stand, "s-write", None, write, "<knowledge_stored/>");
    run(&stand, "claude-code", "kb-marker", &saved);
    assert!(!budget.exists());
    assert!(!marker(&window, "").exists());
}

fn brief(file: &str) -> String {
    format!(r#"<brief target="Lib" type="Class" file="{file}"></brief>"#)
}

#[test]
fn a_brief_opens_the_place_its_target_lives_in_when_this_checkout_holds_it() {
    let stand = stand();
    let answer = brief("ai-council/council-hooks/src/lib.rs");
    let stdin = payload(&stand, "s-2", None, "brief_me_on", &answer);
    run(&stand, "claude-code", "kb-marker", &stdin);
    assert!(marker(&window_of(&stand, "s-2", ""), "council-hooks").is_file());
}

#[test]
fn a_brief_about_a_file_this_checkout_lacks_opens_only_the_window() {
    let stand = stand();
    let stdin = payload(
        &stand,
        "s-3",
        None,
        "brief_me_on",
        &brief("other/services/x/y.py"),
    );
    run(&stand, "claude-code", "kb-marker", &stdin);
    let window = window_of(&stand, "s-3", "");
    assert!(marker(&window, "").is_file());
    let opened = fs::read_dir(&window).unwrap().flatten();
    let markers = opened.filter(|e| e.file_name().to_string_lossy().starts_with("kb-ok-"));
    assert_eq!(markers.count(), 1);
}

#[test]
fn a_subagent_s_call_opens_its_own_window_only() {
    let stand = stand();
    run(
        &stand,
        "claude-code",
        "kb-marker",
        &payload(&stand, "s-4", Some("a1"), "get_knowledge", ""),
    );
    assert!(marker(&window_of(&stand, "s-4", "a1"), "").is_file());
    assert!(!marker(&window_of(&stand, "s-4", ""), "").exists());
}

#[test]
fn nothing_is_marked_without_a_session_or_where_the_gate_does_not_run() {
    let stand = stand();
    run(
        &stand,
        "claude-code",
        "kb-marker",
        &payload(&stand, "", None, "list_knowledge", ""),
    );
    // Gemini CLI speaks Claude Code's fields, and the gate is not registered for it.
    run(
        &stand,
        "gemini-cli",
        "kb-marker",
        &payload(&stand, "s-5", None, "list_knowledge", ""),
    );
    assert!(!marker(&window_of(&stand, "s-5", ""), "").exists());
}

#[test]
fn a_whole_read_is_held_under_the_key_of_the_version_shown() {
    let stand = stand();
    let answer = concat!(
        r#"<knowledge_entry fqn="p::knowledge/note/x" content_hash="h1"><content>a</content></knowledge_entry>"#,
        r#"<knowledge_entry fqn="p::knowledge/note/y" content_hash="h2"><body_window from="0"/></knowledge_entry>"#,
    );
    run(
        &stand,
        "claude-code",
        "knowledge-read",
        &payload(&stand, "s-6", None, "get_knowledge", answer),
    );
    let window = window_of(&stand, "s-6", "");
    let shown = fs::read_to_string(window.join("knowledge-shown")).unwrap();
    assert_eq!(shown, "p::knowledge/note/x\n");
    let whole = fs::read_to_string(window.join("knowledge-whole")).unwrap();
    let fields: Vec<&str> = whole.split_whitespace().collect();
    let key = delivery_key::delivery_key("p::knowledge/note/x", "h1");
    assert_eq!(
        &fields[1..],
        [key.as_str(), "p::knowledge/note/x"],
        "{whole}"
    );
    assert_eq!(key, "c7956a178e513646");
}

#[test]
fn a_read_that_held_nothing_whole_records_nothing() {
    let stand = stand();
    let answer = r#"<knowledge_entry fqn="knowledge/note/x" content_hash="h1">a</knowledge_entry>"#;
    run(
        &stand,
        "claude-code",
        "knowledge-read",
        &payload(&stand, "s-7", Some("a2"), "get_knowledge", answer),
    );
    let window = window_of(&stand, "s-7", "a2");
    assert!(!window.join("knowledge-whole").exists());
    assert!(!window.join("knowledge-shown").exists());
}

fn whole_read(fqn: &str) -> String {
    format!(
        r#"<knowledge_entry fqn="{fqn}" content_hash="h1"><content>a</content></knowledge_entry>"#
    )
}

#[test]
fn a_subagent_s_read_is_held_by_the_subagent_only() {
    let stand = stand();
    run(
        &stand,
        "claude-code",
        "knowledge-read",
        &payload(
            &stand,
            "s-8",
            Some("a3"),
            "get_knowledge",
            &whole_read("p::knowledge/note/x"),
        ),
    );
    assert!(window_of(&stand, "s-8", "a3")
        .join("knowledge-whole")
        .is_file());
    assert!(!window_of(&stand, "s-8", "")
        .join("knowledge-whole")
        .exists());
}

/// A subagent `a4` of session `s-9` with transcripts on disk: its parent's, and its own.
fn subagent_transcripts(stand: &Stand) -> (PathBuf, PathBuf) {
    let transcript = stand.sandbox.path().join("t/session.jsonl");
    let own = stand
        .sandbox
        .path()
        .join("t/session/subagents/agent-a4.jsonl");
    fs::create_dir_all(own.parent().unwrap()).unwrap();
    fs::write(&transcript, "{\"type\":\"user\"}\n").unwrap();
    fs::write(&own, "{\"type\":\"user\"}\n").unwrap();
    (transcript, own)
}

fn read_as_a4(stand: &Stand, transcript: &Path, fqn: &str) {
    let stdin = payload(stand, "s-9", Some("a4"), "get_knowledge", &whole_read(fqn));
    let mut payload: Value = serde_json::from_str(&stdin).unwrap();
    payload["transcript_path"] = json!(transcript.display().to_string());
    run(stand, "claude-code", "knowledge-read", &payload.to_string());
}

/// The window is the subagent's OWN transcript's: a compaction there starts a new window, and a read
/// after it is held in the new one.
#[test]
fn a_read_after_the_reader_s_compaction_is_held_in_its_new_window() {
    let stand = stand();
    let (transcript, own) = subagent_transcripts(&stand);
    read_as_a4(&stand, &transcript, "p::knowledge/note/before");
    let mut text = fs::read_to_string(&own).unwrap();
    text.push_str("{\"type\":\"system\",\"subtype\":\"compact_boundary\"}\n");
    fs::write(&own, text).unwrap();
    read_as_a4(&stand, &transcript, "p::knowledge/note/after");
    let dir = agent_dir(&stand, "s-9", "a4");
    let held = |n: u32| {
        fs::read_to_string(dir.join(format!("window-{n}/knowledge-shown"))).unwrap_or_default()
    };
    assert_eq!(held(0), "p::knowledge/note/before\n");
    assert_eq!(held(1), "p::knowledge/note/after\n");
}
