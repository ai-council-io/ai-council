//! The KB-first gate in Kimi Code, on the session record Kimi Code CLI 2.8.1 wrote itself on a fake
//! model (`tests/transcripts/kimi-code/`, 2026-12-09, HK-7.40) and its payloads
//! (`tests/payloads/kimi-code/`). Kimi names its record in no payload: it lies under
//! `~/.kimi-code/sessions/<folder>/<session_id>/agents/main/wire.jsonl`, found by the payload's
//! `session_id`. Kimi writes a call into the record only after the call's PreToolUse hooks ran, so a hook
//! finds the record holding everything before its own call; the payload names the call
//! (`tool_call_id`, the record's `toolCallId`). Council's tools are in the model's list from the start.
//!
//! In `session.jsonl` the first shell call `cat services/graph-service/x.py` is refused by a hook
//! (`PROBE-DENY-…`), then the model calls `brief_me_on(services/graph-service)`, reads `x.py` and runs
//! `cat reporting/service.py`. In `compacted.jsonl` the same question comes in the first turn, and in
//! the second Kimi compacts (`context.apply_compaction`) before `cat x.py`. The 490 000 characters of
//! filler the probe's prompt hook printed to make Kimi compact are cut to twenty words there.

mod support;

use std::fs;
use std::path::PathBuf;

use council_hooks::adapters::claude_transcripts::CLAUDE_CODE;
use council_hooks::adapters::kimi_record::KIMI_CODE;
use council_hooks::refusal::{self, Debtor, Verdict};
use council_hooks::{project, window};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

const PHRASE: &str = "BLOCKED by the AI Council KB-first gate";
const PROJECT: &str = "p-gate";
const RECORD: &str = include_str!("transcripts/kimi-code/session.jsonl");
const COMPACTED: &str = include_str!("transcripts/kimi-code/compacted.jsonl");
const SAID: &str = include_str!("transcripts/kimi-code/said.jsonl");
const BEFORE_BASH: &str = include_str!("payloads/kimi-code/before-bash.json");
const AFTER_MCP: &str = include_str!("payloads/kimi-code/after-mcp.json");
const PREFIX: &[u8] = b"mcp__ai-council__";
/// The line that compacts `COMPACTED`.
const COMPACTION: &str = "\"type\":\"context.apply_compaction\"";
/// The refused shell call, the knowledge call and the last shell call of `RECORD`, by the model's ids.
const REFUSED_CALL: &str = "call_g0";
const KB_CALL: &str = "call_g1";
const LAST_CALL: &str = "call_g3";
/// The shell call of `COMPACTED` after Kimi compacted.
const AFTER_COMPACTION: &str = "call_g3";

struct Stand {
    sandbox: Sandbox,
    checkout: PathBuf,
    kimi: PathBuf,
}

/// A checkout known to Council as `PROJECT` from a cached resolution, Council's MCP server registered
/// in Kimi's `mcp.json` as the installer writes it (the stdio bridge).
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
    let kimi = PathBuf::from(sandbox.var("HOME")).join(".kimi-code");
    fs::create_dir_all(&kimi).unwrap();
    fs::write(kimi.join("mcp.json"), bridge().to_string()).unwrap();
    Stand {
        sandbox,
        checkout,
        kimi,
    }
}

fn bridge() -> Value {
    json!({"mcpServers": {"ai-council": {
        "command": "/home/user/.claude/hooks/ai-council-bin/council-hooks",
        "args": ["mcp-bridge"],
    }}})
}

/// Where Kimi keeps the record of `session`: a folder named after the working directory, then the
/// session's own.
fn record_path(stand: &Stand, session: &str) -> PathBuf {
    stand
        .kimi
        .join("sessions/wd_proj_0123456789ab")
        .join(session)
        .join("agents/main/wire.jsonl")
}

/// The record's lines before the first that holds `needle`.
fn before(record: &str, needle: &str) -> String {
    let lines: Vec<&str> = record.lines().take_while(|l| !l.contains(needle)).collect();
    assert!(
        lines.len() < record.lines().count(),
        "{needle} is not in the record"
    );
    format!("{}\n", lines.join("\n"))
}

/// The record as the hook of call `id` finds it: Kimi writes the call after its hooks ran.
fn until(record: &str, id: &str) -> String {
    before(record, &called(id))
}

/// What only the line starting call `id` holds (its result's line goes on with `"result"`).
fn called(id: &str) -> String {
    format!("\"toolCallId\":\"{id}\",\"name\"")
}

fn shell(command: &str) -> Value {
    json!({"command": command})
}

fn payload(stand: &Stand, fixture: &str, session: &str, id: &str, input: &Value) -> String {
    let mut payload: Value = serde_json::from_str(fixture).unwrap();
    payload["session_id"] = json!(session);
    payload["cwd"] = json!(stand.checkout.display().to_string());
    payload["tool_input"] = input.clone();
    payload["tool_call_id"] = json!(id);
    payload.to_string()
}

/// The gate's answer to a shell call `id` with `input`, the record standing as it is.
fn ask_gate(stand: &Stand, session: &str, id: &str, input: &Value) -> String {
    let stdin = payload(stand, BEFORE_BASH, session, id, input);
    let output = stand
        .sandbox
        .hook(&["--agent", "kimi-code", "kb-gate"], &stdin);
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    stdout(&output)
}

fn gate(stand: &Stand, record: &str, session: &str, id: &str, input: &Value) -> String {
    let path = record_path(stand, session);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, record).unwrap();
    ask_gate(stand, session, id, input)
}

/// Kimi reads a refusal only as `hookSpecificOutput.permissionDecision`.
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
    shell("cat services/graph-service/x.py")
}

fn read_r() -> Value {
    shell("cat reporting/service.py")
}

#[test]
fn a_read_of_code_before_any_question_is_refused_under_the_payload_s_call() {
    let stand = stand();
    let record = until(RECORD, REFUSED_CALL);
    let answer = gate(&stand, &record, "session_s-1", REFUSED_CALL, &read_x());
    assert!(reason(&answer).contains(PHRASE), "{answer}");
    let log = log(&stand);
    assert!(log.contains(&format!("call {REFUSED_CALL})")), "{log}");
}

#[test]
fn a_question_opens_its_place() {
    let stand = stand();
    let record = until(RECORD, LAST_CALL);
    assert_eq!(
        gate(&stand, &record, "session_s-3", LAST_CALL, &read_x()),
        ""
    );
}

#[test]
fn a_question_about_another_place_does_not_open_this_one() {
    let stand = stand();
    let record = until(RECORD, LAST_CALL);
    let said = reason(&gate(&stand, &record, "session_s-4", LAST_CALL, &read_r()));
    assert!(said.contains(PHRASE), "{said}");
    assert!(said.contains("once"), "the question was counted: {said}");
}

#[test]
fn a_question_asked_before_kimi_s_own_compaction_does_not_count() {
    let stand = stand();
    let record = until(COMPACTED, AFTER_COMPACTION);
    let answer = gate(&stand, &record, "session_s-5", AFTER_COMPACTION, &read_x());
    assert!(reason(&answer).contains(PHRASE), "{answer}");
    let early = before(COMPACTED, COMPACTION);
    assert_eq!(
        gate(&stand, &early, "session_s-5b", "call_g9", &read_x()),
        "",
        "control: before the compaction the question opens the place"
    );
}

/// The record of another session tells nothing about this one: the gate finds the record by the
/// payload's `session_id`, and a session whose record is not there has asked nothing.
#[test]
fn the_record_is_found_by_the_payload_s_session() {
    let stand = stand();
    let record = until(RECORD, LAST_CALL);
    assert_eq!(
        gate(&stand, &record, "session_s-12", LAST_CALL, &read_x()),
        ""
    );
    let other = reason(&ask_gate(&stand, "session_s-13", LAST_CALL, &read_x()));
    assert!(other.contains(PHRASE), "{other}");
}

#[test]
fn without_council_s_mcp_server_the_gate_lets_the_call_through() {
    let stand = stand();
    fs::remove_file(stand.kimi.join("mcp.json")).unwrap();
    let record = until(RECORD, REFUSED_CALL);
    assert_eq!(
        gate(&stand, &record, "session_s-6", REFUSED_CALL, &read_x()),
        ""
    );
}

/// Kimi merges the project's `.kimi-code/mcp.json` over the person's: Council registered there counts.
#[test]
fn council_in_the_project_s_mcp_file_counts() {
    let stand = stand();
    fs::remove_file(stand.kimi.join("mcp.json")).unwrap();
    let project = stand.checkout.join(".kimi-code");
    fs::create_dir_all(&project).unwrap();
    fs::write(project.join("mcp.json"), bridge().to_string()).unwrap();
    let record = until(RECORD, REFUSED_CALL);
    let answer = gate(&stand, &record, "session_s-10", REFUSED_CALL, &read_x());
    assert!(reason(&answer).contains(PHRASE), "{answer}");
}

/// A refused place, then `kb-marker` after Council's tool: the place is open in this window, and
/// Kimi's own compaction shuts it again.
#[test]
fn a_knowledge_call_opens_the_window_until_kimi_compacts() {
    let stand = stand();
    let early = until(RECORD, KB_CALL);
    let refused = gate(&stand, &early, "session_s-7", KB_CALL, &read_r());
    assert!(reason(&refused).contains(PHRASE), "{refused}");
    let asked = json!({"target": "reporting"});
    let mut after: Value = serde_json::from_str(&payload(
        &stand,
        AFTER_MCP,
        "session_s-7",
        "call_g9",
        &asked,
    ))
    .unwrap();
    after["tool_name"] = json!("mcp__ai-council__brief_me_on");
    let marked = stand
        .sandbox
        .hook(&["--agent", "kimi-code", "kb-marker"], &after.to_string());
    assert_eq!(marked.status.code(), Some(0), "{marked:?}");
    assert_eq!(
        ask_gate(&stand, "session_s-7", "call_g2", &read_r()),
        "",
        "the marker did not open the window"
    );
    let compaction = COMPACTED.lines().find(|l| l.contains(COMPACTION)).unwrap();
    let compacted = format!("{early}{compaction}\n");
    let shut = gate(&stand, &compacted, "session_s-7", "call_g8", &read_r());
    assert!(reason(&shut).contains(PHRASE), "{shut}");
}

/// The refusal speaks of Kimi's ways: Council's tools are in its list from the start, it reaches
/// Council through the stdio bridge registered in `~/.kimi-code/mcp.json`, no command of the person's
/// waives the gate.
#[test]
fn the_refusal_names_kimi_s_own_ways_and_none_of_claude_code_s() {
    let stand = stand();
    let record = until(RECORD, REFUSED_CALL);
    let said = reason(&gate(
        &stand,
        &record,
        "session_s-8",
        REFUSED_CALL,
        &read_x(),
    ));
    for word in ["/council-without-kb", "/mcp menu", "ToolSearch"] {
        assert!(!said.contains(word), "Kimi told {word:?}: {said}");
    }
    for word in ["restarting Kimi Code", ".kimi-code/mcp.json"] {
        assert!(said.contains(word), "{word:?}: {said}");
    }
}

fn verdict(record: &str, call: &str, phrase: &str) -> Verdict {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("wire.jsonl");
    fs::write(&path, record).unwrap();
    let debtor = Debtor {
        root: dir.path(),
        session: "s-w",
        agent: "",
        who: "kb-gate",
    };
    let debt = debtor.owe(call, phrase).unwrap();
    refusal::verdict(&debt, &path.display().to_string(), Some(&KIMI_CODE)).0
}

#[test]
fn a_refusal_is_witnessed_in_kimi_s_own_record() {
    let probe = "PROBE-DENY-cat services/graph-service";
    assert_eq!(verdict(RECORD, REFUSED_CALL, probe), Verdict::Arrived);
    assert_eq!(
        verdict(RECORD, REFUSED_CALL, "BLOCKED by another hook"),
        Verdict::Lost
    );
    assert_eq!(verdict(RECORD, KB_CALL, probe), Verdict::Lost);
    assert_eq!(verdict(RECORD, "call_9", probe), Verdict::Unknown);
}

/// A refusal of Council's own opens with its provenance header, and the phrase stands past it; Kimi
/// records the reason as it is. The line is Kimi's own refusal with its reason turned into Council's
/// shape.
#[test]
fn a_refusal_with_council_s_header_is_witnessed() {
    let council = format!(
        "{} — not Bash output]\\nThis message was produced by …\\n\\n{PHRASE}: ask first",
        refusal::NOTICE_OPENING
    );
    let probe = "PROBE-DENY-cat services/graph-service reason line\\nsecond line";
    assert!(RECORD.contains(probe), "the fixture's refusal moved");
    let record = RECORD.replace(probe, &council);
    assert_eq!(verdict(&record, REFUSED_CALL, PHRASE), Verdict::Arrived);
}

/// A call that ran and answered in Council's very words was not refused: Kimi marks a refused call
/// `isError`, and a result without it is the tool's answer. The line is the record's own MCP answer
/// with its text replaced; the control is the same line marked an error.
#[test]
fn a_call_that_ran_is_not_a_refusal_whatever_its_answer_says() {
    let line = RECORD
        .lines()
        .find(|l| l.contains("\"type\":\"tool.result\"") && l.contains(KB_CALL))
        .unwrap();
    let mut record: Value = serde_json::from_str(line).unwrap();
    assert_eq!(record["event"]["result"].get("isError"), None);
    record["event"]["result"]["output"] = json!("PROBE-DENY-x");
    let outcome = (KIMI_CODE.result)(&record, KB_CALL).unwrap();
    assert!(!outcome.refused, "{}", outcome.text);
    record["event"]["result"]["isError"] = json!(true);
    let refused = (KIMI_CODE.result)(&record, KB_CALL).unwrap();
    assert!(
        refused.refused && refused.text == "PROBE-DENY-x",
        "{refused:?}"
    );
    assert_eq!((KIMI_CODE.result)(&record, REFUSED_CALL), None);
}

/// The window a reader holds, before and after the rest of `record` lands.
fn windows(record: &str, cut: &str) -> (PathBuf, PathBuf) {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("wire.jsonl");
    fs::write(&path, before(record, cut)).unwrap();
    let text = path.display().to_string();
    let own = window::Transcript {
        path: &text,
        mark: Some(KIMI_CODE.compaction),
    };
    let first = window::window_dir(dir.path(), "s-win", "", own).unwrap();
    fs::write(&path, record).unwrap();
    let second = window::window_dir(dir.path(), "s-win", "", own).unwrap();
    (first, second)
}

#[test]
fn kimi_s_own_compaction_opens_a_new_window() {
    let (first, second) = windows(COMPACTED, COMPACTION);
    assert_ne!(first.file_name(), second.file_name());
    let (first, second) = windows(RECORD, &called(LAST_CALL));
    assert_eq!(
        first.file_name(),
        second.file_name(),
        "no compaction, one window"
    );
}

/// Control for the form: read as Claude Code's, Kimi's record holds no compaction and no question;
/// the lines that list Council's tools for the model are no question either.
#[test]
fn claude_code_s_form_reads_nothing_in_kimi_s_record() {
    let line = RECORD
        .lines()
        .find(|l| l.contains(&called(KB_CALL)))
        .unwrap();
    let tools = ["brief_me_on"];
    assert_eq!((KIMI_CODE.kb_calls)(line.as_bytes(), PREFIX, &tools), 1);
    assert_eq!((CLAUDE_CODE.kb_calls)(line.as_bytes(), PREFIX, &tools), 0);
    let asked = (KIMI_CODE.kb_inputs)(line.as_bytes(), PREFIX, &tools);
    assert_eq!(asked, [json!({"target": "services/graph-service"})]);
    assert_eq!(
        (KIMI_CODE.kb_calls)(line.as_bytes(), PREFIX, &["list_knowledge"]),
        0
    );
    for listing in ["llm.tools_snapshot", "tool_select.initialized"] {
        let opening = format!("{{\"type\":\"{listing}\"");
        let listed = RECORD.lines().find(|l| l.starts_with(&opening)).unwrap();
        assert!(listed.contains("mcp__ai-council__brief_me_on"), "{listing}");
        assert_eq!((KIMI_CODE.kb_calls)(listed.as_bytes(), PREFIX, &tools), 0);
    }
    let compaction = COMPACTED.lines().find(|l| l.contains(COMPACTION)).unwrap();
    assert!((KIMI_CODE.compaction)(compaction.as_bytes()));
    assert!(!(CLAUDE_CODE.compaction)(compaction.as_bytes()));
    assert!((KIMI_CODE.compaction)(
        b"{\"type\":\"context.clear\",\"agentId\":\"main\"}"
    ));
    let begun = COMPACTED
        .lines()
        .find(|l| l.contains("full_compaction.begin"))
        .unwrap();
    assert!(!(KIMI_CODE.compaction)(begun.as_bytes()));
}

/// The model's own words — its text and its reasoning — are what recall counts; the person's prompt is
/// not.
#[test]
fn kimi_s_own_words_are_its_text_and_its_reasoning() {
    let own_words = KIMI_CODE.own_words.expect("Kimi's form reads its words");
    let words = |needle: &str| {
        let line = RECORD
            .lines()
            .find(|l| l.contains(needle))
            .unwrap_or_else(|| panic!("{needle}"));
        own_words(&serde_json::from_str(line).unwrap())
    };
    assert_eq!(
        words("\"type\":\"text\",\"text\":\"I will ask"),
        "I will ask the knowledge base first."
    );
    assert_eq!(
        words("\"type\":\"think\""),
        "The knowledge base knows this place."
    );
    assert_eq!(words("\"type\":\"turn.prompt\""), "");
    assert_eq!(words("\"type\":\"context.append_message\""), "");
    let counted: usize = SAID
        .lines()
        .map(|l| {
            own_words(&serde_json::from_str(l).unwrap())
                .matches("LedgerProbe")
                .count()
        })
        .sum();
    assert_eq!(
        counted, 5,
        "four in the turn's text and reasoning, one in its last words"
    );
}
