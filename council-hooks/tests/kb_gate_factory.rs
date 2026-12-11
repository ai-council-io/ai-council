//! The KB-first gate in Factory Droid, on the session record Droid 1.25.0 wrote itself on a fake model
//! (`tests/transcripts/factory-droid/`, 2026-12-09) and its payloads (`tests/payloads/factory-droid/`).
//! Droid names its record on every event and holds a call in it by the time the call's hook runs, but
//! its payload names no call: the program reads the call's id from the record — the last `tool_use` of
//! the payload's tool with the payload's input.
//!
//! In `session.jsonl` the first shell call `cat services/graph-service/x.py` is refused by a hook
//! (`PROBE-DENY-…`), then the model loads and calls `brief_me_on(services/graph-service)`, reads
//! `x.py` and runs `cat reporting/service.py`. In `compacted.jsonl` the same question comes before
//! Droid's own compaction (`compaction_state`).

mod support;

use std::fs;
use std::path::PathBuf;

use council_hooks::adapters::claude_transcripts::CLAUDE_CODE;
use council_hooks::adapters::factory_record::FACTORY_DROID;
use council_hooks::refusal::{self, Debtor, Verdict};
use council_hooks::{project, window};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

const PHRASE: &str = "BLOCKED by the AI Council KB-first gate";
const PROJECT: &str = "p-gate";
const RECORD: &str = include_str!("transcripts/factory-droid/session.jsonl");
const COMPACTED: &str = include_str!("transcripts/factory-droid/compacted.jsonl");
const BEFORE_EXECUTE: &str = include_str!("payloads/factory-droid/before-execute.json");
const AFTER_MCP: &str = include_str!("payloads/factory-droid/after-mcp.json");
const PREFIX: &[u8] = b"ai-council___";
/// The line of `RECORD` that calls the knowledge base.
const ASKED: &str = "\"name\":\"ai-council___brief_me_on\"";
const COMPACTION: &str = "\"type\":\"compaction_state\"";
/// The refused shell call, the knowledge call and the last shell call of `RECORD`, by Droid's ids.
const REFUSED_CALL: &str = "call_09a37b19e0d5cbe4_0";
const KB_CALL: &str = "call_ac98e6c52a8e35d4_0";
const LAST_CALL: &str = "call_84ded98c0da01cf9_0";

struct Stand {
    sandbox: Sandbox,
    checkout: PathBuf,
    factory: PathBuf,
}

/// A checkout known to Council as `PROJECT` from a cached resolution, Council's MCP server registered
/// in Droid's `mcp.json` as the installer writes it (the stdio bridge).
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
    let factory = PathBuf::from(sandbox.var("HOME")).join(".factory");
    fs::create_dir_all(&factory).unwrap();
    let bridge = json!({"mcpServers": {"ai-council": {
        "type": "stdio",
        "command": "/home/user/.claude/hooks/ai-council-bin/council-hooks",
        "args": ["mcp-bridge"],
    }}});
    fs::write(factory.join("mcp.json"), bridge.to_string()).unwrap();
    Stand {
        sandbox,
        checkout,
        factory,
    }
}

fn record_path(stand: &Stand, session: &str) -> PathBuf {
    stand
        .factory
        .join("sessions")
        .join("-work-cwd")
        .join(format!("{session}.jsonl"))
}

/// The record's lines up to and including the first that holds `needle` — as a hook of that call
/// finds it: Droid writes the call before its hook runs.
fn through(record: &str, needle: &str) -> String {
    let mut kept = Vec::new();
    for line in record.lines() {
        kept.push(line);
        if line.contains(needle) {
            return format!("{}\n", kept.join("\n"));
        }
    }
    panic!("{needle} is not in the record");
}

/// The record's lines before the first that holds `needle`.
fn before(record: &str, needle: &str) -> String {
    let lines: Vec<&str> = record.lines().take_while(|l| !l.contains(needle)).collect();
    format!("{}\n", lines.join("\n"))
}

/// A shell call as Droid hands it: `command` with the `riskLevel` and `summary` Droid requires.
fn shell(command: &str, summary: &str) -> Value {
    json!({"command": command, "riskLevel": "low", "summary": summary})
}

fn payload(stand: &Stand, fixture: &str, session: &str, input: &Value) -> String {
    let mut payload: Value = serde_json::from_str(fixture).unwrap();
    payload["session_id"] = json!(session);
    payload["cwd"] = json!(stand.checkout.display().to_string());
    payload["transcript_path"] = json!(record_path(stand, session).display().to_string());
    payload["tool_input"] = input.clone();
    payload.to_string()
}

/// The gate's answer to a shell call with `input`, the record standing as it is.
fn ask_gate(stand: &Stand, session: &str, input: &Value) -> String {
    let stdin = payload(stand, BEFORE_EXECUTE, session, input);
    let output = stand
        .sandbox
        .hook(&["--agent", "factory-droid", "kb-gate"], &stdin);
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    stdout(&output)
}

fn gate(stand: &Stand, record: &str, session: &str, input: &Value) -> String {
    let path = record_path(stand, session);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, record).unwrap();
    ask_gate(stand, session, input)
}

/// Droid's refusal is Claude Code's: `hookSpecificOutput.permissionDecision`.
fn reason(answer: &str) -> String {
    let out: Value = serde_json::from_str(answer.trim()).unwrap_or(Value::Null);
    let decision = &out["hookSpecificOutput"];
    assert_eq!(
        decision["permissionDecision"], "deny",
        "not a refusal: {answer}"
    );
    decision["permissionDecisionReason"]
        .as_str()
        .unwrap()
        .to_owned()
}

fn log(stand: &Stand) -> String {
    fs::read_to_string(stand.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default()
}

#[test]
fn a_read_of_code_before_any_question_is_refused() {
    let stand = stand();
    let record = through(RECORD, REFUSED_CALL);
    let input = shell("cat services/graph-service/x.py", "read x");
    assert!(reason(&gate(&stand, &record, "s-1", &input)).contains(PHRASE));
}

/// Droid's payload names no call; the refusal is booked under the id Droid gave the call in its record,
/// so whether it reached the model can be asked of the record afterwards.
#[test]
fn the_call_is_named_by_the_id_droid_gave_it_in_its_record() {
    let stand = stand();
    let input = shell("cat reporting/service.py", "read r");
    let answer = gate(&stand, &through(RECORD, LAST_CALL), "s-2", &input);
    assert!(reason(&answer).contains(PHRASE), "{answer}");
    let log = log(&stand);
    assert!(log.contains(&format!("call {LAST_CALL})")), "{log}");
    assert!(!log.contains("no tool_use_id"), "{log}");
}

/// A refused call the model makes again carries the same input under a new id; the hook names the
/// call it runs for — the latest — not the one already refused. The retry is Droid's own line of the
/// refused call with the id Droid would give a new one.
#[test]
fn a_call_made_again_is_named_by_its_new_id_not_the_refused_one() {
    let stand = stand();
    let refused = through(RECORD, &format!("\"tool_use_id\":\"{REFUSED_CALL}\""));
    let call = RECORD
        .lines()
        .find(|l| l.contains(&format!("\"id\":\"{REFUSED_CALL}\"")))
        .unwrap();
    let retry = call.replace(REFUSED_CALL, "call_0123456789abcdef_0");
    let record = format!("{refused}{retry}\n");
    let input = shell("cat services/graph-service/x.py", "read x");
    assert!(reason(&gate(&stand, &record, "s-9", &input)).contains(PHRASE));
    let log = log(&stand);
    assert!(log.contains("call call_0123456789abcdef_0)"), "{log}");
}

#[test]
fn a_question_about_the_place_in_droid_s_own_record_opens_it() {
    let stand = stand();
    let record = through(RECORD, LAST_CALL);
    let input = shell("cat services/graph-service/x.py", "read x");
    assert_eq!(gate(&stand, &record, "s-3", &input), "");
}

#[test]
fn a_question_about_another_place_does_not_open_this_one() {
    let stand = stand();
    let input = shell("cat reporting/service.py", "read r");
    let said = reason(&gate(&stand, &through(RECORD, LAST_CALL), "s-4", &input));
    assert!(said.contains(PHRASE), "{said}");
    assert!(said.contains("once"), "the question was counted: {said}");
}

#[test]
fn a_question_asked_before_droid_s_own_compaction_does_not_count() {
    let stand = stand();
    let input = shell("cat services/graph-service/x.py", "read x");
    let answer = gate(&stand, COMPACTED, "s-5", &input);
    assert!(reason(&answer).contains(PHRASE), "{answer}");
}

#[test]
fn without_council_s_mcp_server_the_gate_lets_the_call_through() {
    let stand = stand();
    fs::remove_file(stand.factory.join("mcp.json")).unwrap();
    let input = shell("cat services/graph-service/x.py", "read x");
    assert_eq!(
        gate(&stand, &through(RECORD, REFUSED_CALL), "s-6", &input),
        ""
    );
}

/// A refused place, then `kb-marker` after Droid's knowledge call: the place is open in this window,
/// and Droid's own compaction shuts it again.
#[test]
fn a_knowledge_call_opens_the_window_until_droid_compacts() {
    let stand = stand();
    let input = shell("cat reporting/service.py", "read r");
    let early = before(COMPACTED, COMPACTION);
    let refused = gate(&stand, &early, "s-7", &input);
    assert!(reason(&refused).contains(PHRASE), "{refused}");
    let asked = json!({"target": "reporting"});
    let mut after: Value =
        serde_json::from_str(&payload(&stand, AFTER_MCP, "s-7", &asked)).unwrap();
    after["tool_name"] = json!("ai-council___brief_me_on");
    let marked = stand.sandbox.hook(
        &["--agent", "factory-droid", "kb-marker"],
        &after.to_string(),
    );
    assert_eq!(marked.status.code(), Some(0), "{marked:?}");
    assert_eq!(
        ask_gate(&stand, "s-7", &input),
        "",
        "the marker did not open the window"
    );
    let shut = gate(&stand, COMPACTED, "s-7", &input);
    assert!(reason(&shut).contains(PHRASE), "{shut}");
}

/// The refusal speaks of Droid's ways: its MCP tools wait behind `ToolSearch`, it reaches Council
/// through the stdio bridge registered in `~/.factory/mcp.json`, no command of the person's waives the
/// gate.
#[test]
fn the_refusal_names_droid_s_own_ways_and_none_of_claude_code_s() {
    let stand = stand();
    let input = shell("cat services/graph-service/x.py", "read x");
    let said = reason(&gate(&stand, &through(RECORD, REFUSED_CALL), "s-8", &input));
    for word in ["/council-without-kb", "/mcp menu", "mcp__ai-council__"] {
        assert!(!said.contains(word), "Droid told {word:?}: {said}");
    }
    for word in [
        "restarting Droid",
        "ToolSearch(query=\"select:",
        "ai-council___brief_me_on",
        ".factory/mcp.json",
    ] {
        assert!(said.contains(word), "{word:?}: {said}");
    }
}

fn verdict(record: &str, call: &str, phrase: &str) -> Verdict {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("session.jsonl");
    fs::write(&path, record).unwrap();
    let debtor = Debtor {
        root: dir.path(),
        session: "s-w",
        agent: "",
        who: "kb-gate",
    };
    let debt = debtor.owe(call, phrase).unwrap();
    refusal::verdict(&debt, &path.display().to_string(), Some(&FACTORY_DROID)).0
}

#[test]
fn a_refusal_is_witnessed_in_droid_s_own_record() {
    let probe = "PROBE-DENY-cat services/graph-service";
    assert_eq!(verdict(RECORD, REFUSED_CALL, probe), Verdict::Arrived);
    assert_eq!(
        verdict(RECORD, REFUSED_CALL, "BLOCKED by another hook"),
        Verdict::Lost
    );
    assert_eq!(verdict(RECORD, KB_CALL, probe), Verdict::Lost);
    assert_eq!(verdict(RECORD, "call_9", probe), Verdict::Unknown);
}

/// A refusal of Council's own opens with its provenance header, and the phrase stands past it; Droid puts
/// "Error: " before the reason, and the witness reads past Droid's words to find the header. The line is
/// Droid's own refusal with its reason turned into Council's shape.
#[test]
fn a_refusal_with_council_s_header_is_witnessed_past_droid_s_words() {
    let council = format!(
        "{} — not Execute output]\\nThis message was produced by …\\n\\n{PHRASE}: ask first",
        refusal::NOTICE_OPENING
    );
    let probe = "PROBE-DENY-cat services/graph-service reason line\\nsecond line";
    assert!(RECORD.contains(probe), "the fixture's refusal moved");
    let record = RECORD.replace(probe, &council);
    assert_eq!(verdict(&record, REFUSED_CALL, PHRASE), Verdict::Arrived);
}

/// The window a reader holds, before and after the rest of `record` lands.
fn windows(record: &str, cut: &str) -> (PathBuf, PathBuf) {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("session.jsonl");
    fs::write(&path, before(record, cut)).unwrap();
    let text = path.display().to_string();
    let own = window::Transcript {
        path: &text,
        mark: Some(FACTORY_DROID.compaction),
    };
    let first = window::window_dir(dir.path(), "s-win", "", own).unwrap();
    fs::write(&path, record).unwrap();
    let second = window::window_dir(dir.path(), "s-win", "", own).unwrap();
    (first, second)
}

#[test]
fn droid_s_own_compaction_opens_a_new_window() {
    let (first, second) = windows(COMPACTED, COMPACTION);
    assert_ne!(first.file_name(), second.file_name());
    let (first, second) = windows(RECORD, LAST_CALL);
    assert_eq!(
        first.file_name(),
        second.file_name(),
        "no compaction, one window"
    );
}

/// The call's id, read from the record: the `tool_use` of this tool with this input, and no other.
#[test]
fn the_call_s_id_is_the_record_s_tool_use_of_this_tool_with_this_input() {
    let called = FACTORY_DROID
        .called
        .expect("Droid's form reads the call's id");
    let line = RECORD.lines().find(|l| l.contains(LAST_CALL)).unwrap();
    let input = shell("cat reporting/service.py", "read r");
    assert_eq!(
        called(line.as_bytes(), "Execute", &input).as_deref(),
        Some(LAST_CALL)
    );
    let other = shell("cat services/graph-service/x.py", "read x");
    assert_eq!(called(line.as_bytes(), "Execute", &other), None);
    assert_eq!(called(line.as_bytes(), "Read", &input), None);
    let result = RECORD
        .lines()
        .find(|l| l.contains(LAST_CALL) && l.contains("\"tool_result\""))
        .unwrap();
    assert_eq!(called(result.as_bytes(), "Execute", &input), None);
    assert!(
        CLAUDE_CODE.called.is_none(),
        "Claude Code's payload names its call"
    );
}

/// Control for the form: read as Claude Code's, Droid's record holds no compaction and no question;
/// the tool catalog Droid puts in a user message names Council's tools and is no question either.
#[test]
fn claude_code_s_form_reads_nothing_in_droid_s_record() {
    let line = RECORD.lines().find(|l| l.contains(ASKED)).unwrap();
    let tools = ["brief_me_on"];
    assert_eq!((FACTORY_DROID.kb_calls)(line.as_bytes(), PREFIX, &tools), 1);
    assert_eq!((CLAUDE_CODE.kb_calls)(line.as_bytes(), PREFIX, &tools), 0);
    let asked = (FACTORY_DROID.kb_inputs)(line.as_bytes(), PREFIX, &tools);
    assert_eq!(asked, [json!({"target": "services/graph-service"})]);
    let catalog = RECORD
        .lines()
        .find(|l| l.contains("Unified tool catalog") && l.contains("ai-council___brief_me_on"))
        .expect("the record's tool catalog names Council's tool");
    assert_eq!(
        (FACTORY_DROID.kb_calls)(catalog.as_bytes(), PREFIX, &tools),
        0
    );
    let compaction = COMPACTED.lines().find(|l| l.contains(COMPACTION)).unwrap();
    assert!((FACTORY_DROID.compaction)(compaction.as_bytes()));
    assert!(!(CLAUDE_CODE.compaction)(compaction.as_bytes()));
    let notice = COMPACTED
        .lines()
        .find(|l| l.contains("Conversation history has been compacted"))
        .unwrap();
    assert!(!(FACTORY_DROID.compaction)(notice.as_bytes()));
}

/// The model's own words — the text beside its call — are what recall counts; a user message is not.
#[test]
fn droid_s_own_words_are_the_text_of_its_turn() {
    let own_words = FACTORY_DROID
        .own_words
        .expect("Droid's form reads its words");
    let turn: Value =
        serde_json::from_str(RECORD.lines().find(|l| l.contains(ASKED)).unwrap()).unwrap();
    assert_eq!(own_words(&turn), "I will ask the knowledge base first.");
    let prompt: Value = serde_json::from_str(
        RECORD
            .lines()
            .find(|l| l.contains("\"text\":\"probe prompt\""))
            .unwrap(),
    )
    .unwrap();
    assert_eq!(own_words(&prompt), "");
}
