//! The KB-first gate in GitHub Copilot CLI, on the session record Copilot 1.0.118 wrote itself on a
//! fake model (`tests/transcripts/copilot-cli/`, 2026-12-03) and its payloads
//! (`tests/payloads/copilot-cli/`). Copilot names its record only on Stop, so the program finds it
//! where Copilot keeps it — `${COPILOT_HOME:-~/.copilot}/session-state/<session>/events.jsonl` — and
//! Copilot writes it a few tens of milliseconds late, so a hook waits until the record holds the start
//! of its own call.
//!
//! In the record `call_0` is a shell call a hook refused (`PROBE-DENY-REASON`), `call_1` the knowledge
//! call `brief_me_on(services/graph-service)`, `call_2` a file read.

mod support;

use std::fs;
use std::path::PathBuf;
use std::time::Duration;

use council_hooks::adapters::claude_transcripts::CLAUDE_CODE;
use council_hooks::adapters::copilot_record::COPILOT_CLI;
use council_hooks::refusal::{self, Debtor, Verdict};
use council_hooks::{project, window};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

const PHRASE: &str = "BLOCKED by the AI Council KB-first gate";
const PROJECT: &str = "p-gate";
const RECORD: &str = include_str!("transcripts/copilot-cli/events.jsonl");
const COMPACTED: &str = include_str!("transcripts/copilot-cli/events-compacted.jsonl");
const BEFORE_BASH: &str = include_str!("payloads/copilot-cli/before-bash.json");
const AFTER_KB: &str = include_str!("payloads/copilot-cli/after-mcp-kb.json");
/// The line of `RECORD` that starts the knowledge call.
const ASKED: &str = "\"toolName\":\"ai-council-brief_me_on\"";
const COMPACTION: &str = "\"type\":\"session.compaction_complete\"";

struct Stand {
    sandbox: Sandbox,
    checkout: PathBuf,
    copilot_home: PathBuf,
}

/// A checkout known to Council as `PROJECT` from a cached resolution, Council's MCP server registered
/// in Copilot's `mcp-config.json` as the installer writes it (the stdio bridge).
fn stand() -> Stand {
    let sandbox = Sandbox::new();
    let checkout = sandbox.path().join("proj");
    for file in ["services/graph-service/x.py", "reporting/service.py"] {
        fs::create_dir_all(checkout.join(file).parent().unwrap()).unwrap();
        fs::write(checkout.join(file), "x = 1\n").unwrap();
    }
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let cache = project::resolution_file(&root, &checkout, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(&cache, PROJECT).unwrap();
    let copilot_home = PathBuf::from(sandbox.var("HOME")).join(".copilot");
    fs::create_dir_all(&copilot_home).unwrap();
    let bridge = json!({"mcpServers": {"ai-council": {
        "type": "stdio",
        "command": "/home/user/.claude/hooks/ai-council-bin/council-hooks",
        "args": ["mcp-bridge"],
        "tools": ["*"],
    }}});
    fs::write(copilot_home.join("mcp-config.json"), bridge.to_string()).unwrap();
    Stand {
        sandbox,
        checkout,
        copilot_home,
    }
}

/// Where Copilot keeps the record of `session`.
fn record_of(stand: &Stand, session: &str) -> PathBuf {
    stand
        .copilot_home
        .join("session-state")
        .join(session)
        .join("events.jsonl")
}

fn put_record(stand: &Stand, session: &str, record: &str) {
    let path = record_of(stand, session);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, record).unwrap();
}

/// The record's lines before the first that holds `needle`.
fn before(record: &str, needle: &str) -> String {
    let lines: Vec<&str> = record.lines().take_while(|l| !l.contains(needle)).collect();
    format!("{}\n", lines.join("\n"))
}

fn payload(stand: &Stand, fixture: &str, session: &str, call: &str, command: &str) -> String {
    let mut payload: Value = serde_json::from_str(fixture).unwrap();
    payload["session_id"] = json!(session);
    payload["cwd"] = json!(stand.checkout.display().to_string());
    payload["tool_use_id"] = json!(call);
    if !command.is_empty() {
        payload["tool_input"] = json!({ "command": command });
    }
    payload.to_string()
}

/// The gate's answer to a shell `command` made as `call`, the record standing as it is.
fn ask_gate(stand: &Stand, session: &str, call: &str, command: &str) -> String {
    let stdin = payload(stand, BEFORE_BASH, session, call, command);
    let output = stand
        .sandbox
        .hook(&["--agent", "copilot-cli", "kb-gate"], &stdin);
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    stdout(&output)
}

fn gate(stand: &Stand, record: &str, session: &str, call: &str, command: &str) -> String {
    put_record(stand, session, record);
    ask_gate(stand, session, call, command)
}

/// Copilot's refusal: a top-level `permissionDecision`.
fn reason(answer: &str) -> String {
    let out: Value = serde_json::from_str(answer.trim()).unwrap_or(Value::Null);
    assert_eq!(out["permissionDecision"], "deny", "not a refusal: {answer}");
    out["permissionDecisionReason"].as_str().unwrap().to_owned()
}

#[test]
fn a_read_of_code_before_any_question_is_refused() {
    let stand = stand();
    let record = before(RECORD, ASKED);
    let answer = gate(
        &stand,
        &record,
        "s-1",
        "call_0",
        "cat services/graph-service/x.py",
    );
    assert!(reason(&answer).contains(PHRASE), "{answer}");
}

#[test]
fn a_question_about_the_place_in_copilot_s_own_record_opens_it() {
    let stand = stand();
    let command = "cat services/graph-service/x.py";
    assert_eq!(gate(&stand, RECORD, "s-2", "call_2", command), "");
}

#[test]
fn a_question_about_another_place_does_not_open_this_one() {
    let stand = stand();
    let answer = gate(&stand, RECORD, "s-3", "call_2", "cat reporting/service.py");
    let said = reason(&answer);
    assert!(said.contains(PHRASE), "{said}");
    assert!(said.contains("once"), "the question was counted: {said}");
}

#[test]
fn a_question_asked_before_copilot_s_own_compaction_does_not_count() {
    let stand = stand();
    let command = "cat services/graph-service/x.py";
    let answer = gate(&stand, COMPACTED, "s-4", "call_2", command);
    assert!(reason(&answer).contains(PHRASE), "{answer}");
}

#[test]
fn without_council_s_mcp_server_the_gate_lets_the_call_through() {
    let stand = stand();
    fs::remove_file(stand.copilot_home.join("mcp-config.json")).unwrap();
    let record = before(RECORD, ASKED);
    let command = "cat services/graph-service/x.py";
    assert_eq!(gate(&stand, &record, "s-5", "call_0", command), "");
}

/// `COPILOT_HOME` moves the record with it, as it moves the rest of Copilot's state.
#[test]
fn the_record_is_read_where_copilot_home_puts_it() {
    let mut stand = stand();
    let moved = stand.sandbox.path().join("elsewhere");
    fs::create_dir_all(&moved).unwrap();
    fs::rename(
        stand.copilot_home.join("mcp-config.json"),
        moved.join("mcp-config.json"),
    )
    .unwrap();
    stand
        .sandbox
        .set("COPILOT_HOME", &moved.display().to_string());
    stand.copilot_home = moved;
    let command = "cat services/graph-service/x.py";
    assert_eq!(gate(&stand, RECORD, "s-6", "call_2", command), "");
}

/// Copilot writes its record late: the start of the call a hook runs for lands tens of milliseconds
/// after the hook started (measured 30–42 ms). A gate reading at once would not see the question the
/// model asked just before; it waits for its own call's start.
#[test]
fn a_record_that_catches_up_after_the_hook_started_is_read_whole() {
    let stand = stand();
    let lines: Vec<&str> = RECORD.lines().collect();
    let own = lines
        .iter()
        .position(|l| l.contains("\"tool.execution_start\"") && l.contains("\"call_2\""))
        .unwrap();
    // As a hook found it at once in the probe: the question just asked is not written yet.
    put_record(&stand, "s-7", &before(RECORD, ASKED));
    let path = record_of(&stand, "s-7");
    let rest = format!("{}\n", lines[..=own].join("\n"));
    let writer = std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(250));
        fs::write(path, rest).unwrap();
    });
    let answer = ask_gate(&stand, "s-7", "call_2", "cat services/graph-service/x.py");
    writer.join().unwrap();
    assert_eq!(answer, "", "the gate read the record before it caught up");
}

/// A record that never shows the call's start is read as it stands once the wait is over: the hook
/// does not hang on it.
#[test]
fn a_record_that_never_catches_up_is_read_as_it_stands() {
    let stand = stand();
    let started = std::time::Instant::now();
    let command = "cat services/graph-service/x.py";
    let answer = gate(&stand, RECORD, "s-8", "call_9", command);
    assert_eq!(answer, "", "the record as it stands holds the question");
    assert!(
        started.elapsed() < Duration::from_secs(4),
        "{:?}",
        started.elapsed()
    );
}

/// A refused place, then `kb-marker` after Copilot's knowledge call: the place is open in this window,
/// and Copilot's own compaction shuts it again.
#[test]
fn a_knowledge_call_opens_the_window_until_copilot_compacts() {
    let stand = stand();
    let early = before(COMPACTED, COMPACTION);
    let refused = gate(&stand, &early, "s-9", "call_2", "cat reporting/service.py");
    assert!(reason(&refused).contains(PHRASE), "{refused}");
    let after = payload(&stand, AFTER_KB, "s-9", "call_1", "");
    let marked = stand
        .sandbox
        .hook(&["--agent", "copilot-cli", "kb-marker"], &after);
    assert_eq!(marked.status.code(), Some(0), "{marked:?}");
    let open = ask_gate(&stand, "s-9", "call_2", "cat reporting/service.py");
    assert_eq!(open, "", "the marker did not open the window: {open}");
    let shut = gate(
        &stand,
        COMPACTED,
        "s-9",
        "call_2",
        "cat reporting/service.py",
    );
    assert!(reason(&shut).contains(PHRASE), "{shut}");
}

/// The refusal speaks of Copilot's ways: its tools are listed up front, it reaches Council through the
/// stdio bridge, no command of the person's waives the gate.
#[test]
fn the_refusal_names_copilot_s_own_ways_and_none_of_claude_code_s() {
    let stand = stand();
    let record = before(RECORD, ASKED);
    let said = reason(&gate(
        &stand,
        &record,
        "s-10",
        "call_0",
        "cat services/graph-service/x.py",
    ));
    for word in ["ToolSearch", "/council-without-kb", "/mcp menu"] {
        assert!(!said.contains(word), "Copilot told {word:?}: {said}");
    }
    for word in [
        "restarting Copilot CLI",
        "(kb_gate_enabled)",
        "If the ai-council-* knowledge tools",
        "mcp-config.json",
    ] {
        assert!(said.contains(word), "{word:?}: {said}");
    }
}

fn verdict(record: &str, call: &str, phrase: &str) -> Verdict {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("events.jsonl");
    fs::write(&path, record).unwrap();
    let debtor = Debtor {
        root: dir.path(),
        session: "s-w",
        agent: "",
        who: "kb-gate",
    };
    let debt = debtor.owe(call, phrase).unwrap();
    refusal::verdict(&debt, &path.display().to_string(), Some(&COPILOT_CLI)).0
}

#[test]
fn a_refusal_is_witnessed_in_copilot_s_own_record() {
    assert_eq!(
        verdict(RECORD, "call_0", "PROBE-DENY-REASON"),
        Verdict::Arrived
    );
    assert_eq!(
        verdict(RECORD, "call_0", "BLOCKED by another hook"),
        Verdict::Lost
    );
    assert_eq!(
        verdict(RECORD, "call_1", "PROBE-DENY-REASON"),
        Verdict::Lost
    );
    assert_eq!(
        verdict(RECORD, "call_9", "PROBE-DENY-REASON"),
        Verdict::Unknown
    );
}

/// The window a reader holds, before and after the rest of `record` lands.
fn windows(record: &str, cut: &str) -> (PathBuf, PathBuf) {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("events.jsonl");
    fs::write(&path, before(record, cut)).unwrap();
    let text = path.display().to_string();
    let own = window::Transcript {
        path: &text,
        mark: Some(COPILOT_CLI.compaction),
    };
    let first = window::window_dir(dir.path(), "s-win", "", own).unwrap();
    fs::write(&path, record).unwrap();
    let second = window::window_dir(dir.path(), "s-win", "", own).unwrap();
    (first, second)
}

#[test]
fn copilot_s_own_compaction_opens_a_new_window_and_a_failed_one_does_not() {
    let (first, second) = windows(COMPACTED, COMPACTION);
    assert_ne!(first.file_name(), second.file_name());
    // A compaction that did not apply leaves the model's context as it was. The line is Copilot's own
    // with its outcome turned, which Copilot writes for a compaction that failed (`success:false`).
    let failed = COMPACTED.replace(
        "\"success\":true,\"outcome\":\"applied\"",
        "\"success\":false,\"outcome\":\"failed\"",
    );
    assert_ne!(failed, COMPACTED, "the fixture's compaction line moved");
    let (first, second) = windows(&failed, COMPACTION);
    assert_eq!(first.file_name(), second.file_name());
}

/// Control for the form: read as Claude Code's, Copilot's record holds no compaction and no question.
#[test]
fn claude_code_s_form_reads_nothing_in_copilot_s_record() {
    let line = RECORD.lines().find(|l| l.contains(ASKED)).unwrap();
    let tools = ["brief_me_on"];
    assert_eq!(
        (COPILOT_CLI.kb_calls)(line.as_bytes(), b"ai-council-", &tools),
        1
    );
    assert_eq!(
        (CLAUDE_CODE.kb_calls)(line.as_bytes(), b"ai-council-", &tools),
        0
    );
    let asked = (COPILOT_CLI.kb_inputs)(line.as_bytes(), b"ai-council-", &tools);
    assert_eq!(asked, [json!({"target": "services/graph-service"})]);
    let request = RECORD
        .lines()
        .find(|l| l.contains("\"assistant.message\"") && l.contains("brief_me_on"))
        .unwrap();
    assert_eq!(
        (COPILOT_CLI.kb_calls)(request.as_bytes(), b"ai-council-", &tools),
        0,
        "the model's request is not counted beside the call's start"
    );
    let compaction = COMPACTED.lines().find(|l| l.contains(COMPACTION)).unwrap();
    assert!((COPILOT_CLI.compaction)(compaction.as_bytes()));
    assert!(!(CLAUDE_CODE.compaction)(compaction.as_bytes()));
}
