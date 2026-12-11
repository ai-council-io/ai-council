//! The KB-first gate in CodeBuddy Code, on the session record CodeBuddy 2.188.1 wrote itself on a fake
//! model (`tests/transcripts/codebuddy/`, 2026-12-09) and its payloads (`tests/payloads/codebuddy/`).
//! CodeBuddy names its record on every event and holds a call in it by the time the call's hook runs;
//! its payload names the call (`tool_use_id`, the record's `callId`). Council's tools wait behind
//! `ToolSearch`, and the record holds a call of one only as `DeferExecuteTool` naming it.
//!
//! In `session.jsonl` the first shell call `cat services/graph-service/x.py` is refused by a hook
//! (`PROBE-DENY-…`), then the model calls `brief_me_on(services/graph-service)` through
//! `DeferExecuteTool`, reads `x.py` and runs `cat reporting/service.py`. In `compacted.jsonl` the same
//! question comes before CodeBuddy's own compaction (a summary message), and `cat x.py` after it.

mod support;

use std::fs;
use std::path::PathBuf;

use council_hooks::adapters::claude_transcripts::CLAUDE_CODE;
use council_hooks::adapters::codebuddy_record::CODEBUDDY;
use council_hooks::refusal::{self, Debtor, Verdict};
use council_hooks::{project, window};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

const PHRASE: &str = "BLOCKED by the AI Council KB-first gate";
const PROJECT: &str = "p-gate";
const RECORD: &str = include_str!("transcripts/codebuddy/session.jsonl");
const COMPACTED: &str = include_str!("transcripts/codebuddy/compacted.jsonl");
const BEFORE_BASH: &str = include_str!("payloads/codebuddy/before-bash.json");
const AFTER_MCP: &str = include_str!("payloads/codebuddy/after-mcp.json");
const PREFIX: &[u8] = b"mcp__ai-council__";
/// The line of `RECORD` that calls the knowledge base, and the summary that compacts `COMPACTED`.
const ASKED: &str = "\"callId\":\"call_m1\"";
const COMPACTION: &str = "\"isSummary\":true";
/// The refused shell call, the knowledge call and the last shell call of `RECORD`, by the model's ids.
const REFUSED_CALL: &str = "call_m0";
const KB_CALL: &str = "call_m1";
const LAST_CALL: &str = "call_m3";
/// The shell call of `COMPACTED` after CodeBuddy compacted.
const AFTER_COMPACTION: &str = "call_g4";

struct Stand {
    sandbox: Sandbox,
    checkout: PathBuf,
    codebuddy: PathBuf,
}

/// A checkout known to Council as `PROJECT` from a cached resolution, Council's MCP server registered
/// in CodeBuddy's `.mcp.json` as the installer writes it (the stdio bridge).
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
    let codebuddy = PathBuf::from(sandbox.var("HOME")).join(".codebuddy");
    fs::create_dir_all(&codebuddy).unwrap();
    fs::write(codebuddy.join(".mcp.json"), bridge().to_string()).unwrap();
    Stand {
        sandbox,
        checkout,
        codebuddy,
    }
}

fn bridge() -> Value {
    json!({"mcpServers": {"ai-council": {
        "type": "stdio",
        "command": "/home/user/.claude/hooks/ai-council-bin/council-hooks",
        "args": ["mcp-bridge"],
    }}})
}

fn record_path(stand: &Stand, session: &str) -> PathBuf {
    stand
        .codebuddy
        .join("projects")
        .join("work-cwd")
        .join(format!("{session}.jsonl"))
}

/// The record's lines up to and including the first that holds `needle` — as a hook of that call
/// finds it: CodeBuddy writes the call before its hook runs.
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

fn call(id: &str) -> String {
    format!("\"callId\":\"{id}\"")
}

/// A shell call as CodeBuddy hands it: `command` with the `description` its Bash tool asks for.
fn shell(command: &str, description: &str) -> Value {
    json!({"command": command, "description": description})
}

fn payload(stand: &Stand, fixture: &str, session: &str, id: &str, input: &Value) -> String {
    let mut payload: Value = serde_json::from_str(fixture).unwrap();
    payload["session_id"] = json!(session);
    payload["cwd"] = json!(stand.checkout.display().to_string());
    payload["transcript_path"] = json!(record_path(stand, session).display().to_string());
    payload["tool_input"] = input.clone();
    payload["tool_use_id"] = json!(id);
    payload["call_id"] = json!(id);
    payload.to_string()
}

/// The gate's answer to a shell call `id` with `input`, the record standing as it is.
fn ask_gate(stand: &Stand, session: &str, id: &str, input: &Value) -> String {
    let stdin = payload(stand, BEFORE_BASH, session, id, input);
    let output = stand
        .sandbox
        .hook(&["--agent", "codebuddy", "kb-gate"], &stdin);
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    stdout(&output)
}

fn gate(stand: &Stand, record: &str, session: &str, id: &str, input: &Value) -> String {
    let path = record_path(stand, session);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, record).unwrap();
    ask_gate(stand, session, id, input)
}

/// CodeBuddy's refusal is Claude Code's: `hookSpecificOutput.permissionDecision`.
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

fn read_x() -> Value {
    shell("cat services/graph-service/x.py", "read x")
}

fn read_r() -> Value {
    shell("cat reporting/service.py", "read r")
}

#[test]
fn a_read_of_code_before_any_question_is_refused_under_the_payload_s_call() {
    let stand = stand();
    let record = through(RECORD, &call(REFUSED_CALL));
    let answer = gate(&stand, &record, "s-1", REFUSED_CALL, &read_x());
    assert!(reason(&answer).contains(PHRASE), "{answer}");
    let log = log(&stand);
    assert!(log.contains(&format!("call {REFUSED_CALL})")), "{log}");
}

#[test]
fn a_question_through_defer_execute_tool_opens_its_place() {
    let stand = stand();
    let record = through(RECORD, &call(LAST_CALL));
    assert_eq!(gate(&stand, &record, "s-3", LAST_CALL, &read_x()), "");
}

#[test]
fn a_question_about_another_place_does_not_open_this_one() {
    let stand = stand();
    let record = through(RECORD, &call(LAST_CALL));
    let said = reason(&gate(&stand, &record, "s-4", LAST_CALL, &read_r()));
    assert!(said.contains(PHRASE), "{said}");
    assert!(said.contains("once"), "the question was counted: {said}");
}

#[test]
fn a_question_asked_before_codebuddy_s_own_compaction_does_not_count() {
    let stand = stand();
    let record = through(COMPACTED, &call(AFTER_COMPACTION));
    let answer = gate(&stand, &record, "s-5", AFTER_COMPACTION, &read_x());
    assert!(reason(&answer).contains(PHRASE), "{answer}");
    let early = before(COMPACTED, COMPACTION);
    assert_eq!(
        gate(&stand, &early, "s-5b", "call_g2", &read_x()),
        "",
        "control: before the compaction the question opens the place"
    );
}

#[test]
fn without_council_s_mcp_server_the_gate_lets_the_call_through() {
    let stand = stand();
    fs::remove_file(stand.codebuddy.join(".mcp.json")).unwrap();
    let record = through(RECORD, &call(REFUSED_CALL));
    assert_eq!(gate(&stand, &record, "s-6", REFUSED_CALL, &read_x()), "");
}

/// CodeBuddy reads ONE user MCP file, the first of `.mcp.json`, `mcp.json` and `~/.codebuddy.json`
/// that exists: Council in `mcp.json` counts only while there is no `.mcp.json`.
#[test]
fn council_counts_in_the_one_mcp_file_codebuddy_reads() {
    let stand = stand();
    let record = through(RECORD, &call(REFUSED_CALL));
    fs::rename(
        stand.codebuddy.join(".mcp.json"),
        stand.codebuddy.join("mcp.json"),
    )
    .unwrap();
    let answer = gate(&stand, &record, "s-10", REFUSED_CALL, &read_x());
    assert!(reason(&answer).contains(PHRASE), "{answer}");
    fs::write(stand.codebuddy.join(".mcp.json"), "{\"mcpServers\": {}}").unwrap();
    assert_eq!(
        gate(&stand, &record, "s-11", REFUSED_CALL, &read_x()),
        "",
        "a .mcp.json without Council hides mcp.json from CodeBuddy"
    );
}

/// A refused place, then `kb-marker` after the inner call of Council's tool: the place is open in this
/// window, and CodeBuddy's own compaction shuts it again.
#[test]
fn a_knowledge_call_opens_the_window_until_codebuddy_compacts() {
    let stand = stand();
    let early = before(COMPACTED, COMPACTION);
    let refused = gate(&stand, &early, "s-7", "call_g2", &read_r());
    assert!(reason(&refused).contains(PHRASE), "{refused}");
    let asked = json!({"target": "reporting"});
    let mut after: Value =
        serde_json::from_str(&payload(&stand, AFTER_MCP, "s-7", "call_g9", &asked)).unwrap();
    after["tool_name"] = json!("mcp__ai-council__brief_me_on");
    let marked = stand
        .sandbox
        .hook(&["--agent", "codebuddy", "kb-marker"], &after.to_string());
    assert_eq!(marked.status.code(), Some(0), "{marked:?}");
    assert_eq!(
        ask_gate(&stand, "s-7", "call_g2", &read_r()),
        "",
        "the marker did not open the window"
    );
    let shut = gate(&stand, COMPACTED, "s-7", AFTER_COMPACTION, &read_r());
    assert!(reason(&shut).contains(PHRASE), "{shut}");
}

/// The refusal speaks of CodeBuddy's ways: its MCP tools wait behind `ToolSearch` and are called
/// through `DeferExecuteTool`, it reaches Council through the stdio bridge registered in
/// `~/.codebuddy/.mcp.json`, no command of the person's waives the gate.
#[test]
fn the_refusal_names_codebuddy_s_own_ways_and_none_of_claude_code_s() {
    let stand = stand();
    let record = through(RECORD, &call(REFUSED_CALL));
    let said = reason(&gate(&stand, &record, "s-8", REFUSED_CALL, &read_x()));
    for word in ["/council-without-kb", "/mcp menu", "ToolSearch(\"select:"] {
        assert!(!said.contains(word), "CodeBuddy told {word:?}: {said}");
    }
    for word in [
        "restarting CodeBuddy",
        "ToolSearch(queries=",
        "DeferExecuteTool(toolName=\"mcp__ai-council__",
        ".codebuddy/.mcp.json",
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
    refusal::verdict(&debt, &path.display().to_string(), Some(&CODEBUDDY)).0
}

#[test]
fn a_refusal_is_witnessed_in_codebuddy_s_own_record() {
    let probe = "PROBE-DENY-cat services/graph-service";
    assert_eq!(verdict(RECORD, REFUSED_CALL, probe), Verdict::Arrived);
    assert_eq!(
        verdict(RECORD, REFUSED_CALL, "BLOCKED by another hook"),
        Verdict::Lost
    );
    assert_eq!(verdict(RECORD, KB_CALL, probe), Verdict::Lost);
    assert_eq!(verdict(RECORD, "call_9", probe), Verdict::Unknown);
}

/// A refusal of Council's own opens with its provenance header, and the phrase stands past it;
/// CodeBuddy puts "Error: PreToolUse:Bash hook blocked this tool call: " before the reason, and the
/// witness reads past those words to find the header. The line is CodeBuddy's own refusal with its
/// reason turned into Council's shape.
#[test]
fn a_refusal_with_council_s_header_is_witnessed_past_codebuddy_s_words() {
    let council = format!(
        "{} — not Bash output]\\nThis message was produced by …\\n\\n{PHRASE}: ask first",
        refusal::NOTICE_OPENING
    );
    let probe = "PROBE-DENY-cat services/graph-service reason line\\nsecond line";
    assert!(RECORD.contains(probe), "the fixture's refusal moved");
    let record = RECORD.replace(probe, &council);
    assert_eq!(verdict(&record, REFUSED_CALL, PHRASE), Verdict::Arrived);
}

/// A call that ran and answered in the refusal's very words was not refused: CodeBuddy marks a refusal
/// `incomplete`, and only an incomplete result in its refusal words is one. The line is the record's own
/// completed MCP answer with its text replaced; the control is the record's refusal.
#[test]
fn a_call_that_ran_is_not_a_refusal_whatever_its_answer_says() {
    let line = RECORD
        .lines()
        .find(|l| l.contains(&call(KB_CALL)) && l.contains("\"function_call_result\""))
        .unwrap();
    let mut record: Value = serde_json::from_str(line).unwrap();
    assert_eq!(record["status"], "completed");
    let words = "Error: PreToolUse:Bash hook blocked this tool call: PROBE-DENY-x";
    record["output"]["text"] = json!(words);
    let outcome = (CODEBUDDY.result)(&record, KB_CALL).unwrap();
    assert!(!outcome.refused, "{}", outcome.text);
    record["status"] = json!("incomplete");
    let refused = (CODEBUDDY.result)(&record, KB_CALL).unwrap();
    assert!(
        refused.refused && refused.text == "PROBE-DENY-x",
        "{refused:?}"
    );
}

/// The window a reader holds, before and after the rest of `record` lands.
fn windows(record: &str, cut: &str) -> (PathBuf, PathBuf) {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("session.jsonl");
    fs::write(&path, before(record, cut)).unwrap();
    let text = path.display().to_string();
    let own = window::Transcript {
        path: &text,
        mark: Some(CODEBUDDY.compaction),
    };
    let first = window::window_dir(dir.path(), "s-win", "", own).unwrap();
    fs::write(&path, record).unwrap();
    let second = window::window_dir(dir.path(), "s-win", "", own).unwrap();
    (first, second)
}

#[test]
fn codebuddy_s_own_compaction_opens_a_new_window() {
    let (first, second) = windows(COMPACTED, COMPACTION);
    assert_ne!(first.file_name(), second.file_name());
    let (first, second) = windows(RECORD, &call(LAST_CALL));
    assert_eq!(
        first.file_name(),
        second.file_name(),
        "no compaction, one window"
    );
}

/// Control for the form: read as Claude Code's, CodeBuddy's record holds no compaction and no
/// question; the answer to `ToolSearch`, which names Council's tool, is no question either, and
/// neither is the message that continues the conversation after the summary.
#[test]
fn claude_code_s_form_reads_nothing_in_codebuddy_s_record() {
    let line = RECORD.lines().find(|l| l.contains(ASKED)).unwrap();
    let tools = ["brief_me_on"];
    assert_eq!((CODEBUDDY.kb_calls)(line.as_bytes(), PREFIX, &tools), 1);
    assert_eq!((CLAUDE_CODE.kb_calls)(line.as_bytes(), PREFIX, &tools), 0);
    let asked = (CODEBUDDY.kb_inputs)(line.as_bytes(), PREFIX, &tools);
    assert_eq!(asked, [json!({"target": "services/graph-service"})]);
    assert_eq!(
        (CODEBUDDY.kb_calls)(line.as_bytes(), PREFIX, &["list_knowledge"]),
        0
    );
    let found = RECORD
        .lines()
        .find(|l| {
            l.contains("\"function_call_result\"") && l.contains("mcp__ai-council__brief_me_on")
        })
        .expect("the answer to ToolSearch names Council's tool");
    assert_eq!((CODEBUDDY.kb_calls)(found.as_bytes(), PREFIX, &tools), 0);
    let compaction = COMPACTED.lines().find(|l| l.contains(COMPACTION)).unwrap();
    assert!((CODEBUDDY.compaction)(compaction.as_bytes()));
    assert!(!(CLAUDE_CODE.compaction)(compaction.as_bytes()));
    let continued = COMPACTED
        .lines()
        .find(|l| l.contains("isCompactContinue"))
        .unwrap();
    assert!(!(CODEBUDDY.compaction)(continued.as_bytes()));
}

/// The model's own words — its text and its reasoning — are what recall counts; the person's prompt is
/// not, and neither is the copy of the reasoning CodeBuddy keeps on the call.
#[test]
fn codebuddy_s_own_words_are_its_text_and_its_reasoning() {
    let own_words = CODEBUDDY
        .own_words
        .expect("CodeBuddy's form reads its words");
    let words = |needle: &str| {
        let line = RECORD
            .lines()
            .find(|l| l.contains(needle))
            .unwrap_or_else(|| panic!("{needle}"));
        own_words(&serde_json::from_str(line).unwrap())
    };
    assert_eq!(
        words("\"type\":\"output_text\",\"text\":\"I will ask"),
        "I will ask the knowledge base first."
    );
    assert_eq!(
        words("\"type\":\"reasoning\""),
        "The knowledge base knows this place."
    );
    assert_eq!(words("\"text\":\"LedgerProbe please"), "");
    assert_eq!(words(ASKED), "", "the call's copy of the reasoning");
}
