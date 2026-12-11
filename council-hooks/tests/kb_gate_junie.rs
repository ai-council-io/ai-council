//! The KB-first gate in Junie CLI, on the state Junie 26.11.4 (4231.2) wrote itself on a fake model
//! (`tests/transcripts/junie/`, 2026-12-10, HK-7.41) and its payloads (`tests/payloads/junie/`).
//! Junie names its record in no payload: it lies at
//! `${JUNIE_HOME:-~/.junie}/sessions/<session_id>/state.json`, found by the payload's `session_id`.
//! The state is written before a call's `PreToolUse` hooks start, so a hook finds the steps before its
//! own call and not the call itself; the payload names the call (`tool_use_id`, the record's
//! `toolCallId.id`). Council's tools reach the model after `enable_mcp`.
//!
//! What was changed by hand in the records, and nothing else: the agent's own text and reasoning in
//! `said.json` (the probe's model said `PROBE-SAID` and `PROBE-THOUGHT` — the term recall counts was
//! put there instead), the knowledge call's input in `asked.json` (the probe asked `{"tags":
//! "hk-index"}`, which names no place), that call's NAME in `unasked.json` (`list_projects`, a call of
//! Council that asks the base nothing), and the paths (`/work/…` for the sandbox's). In `state.json`
//! the steps are, in order: the issue, `bash cat notes.txt`, `enable_mcp`, the knowledge call (no
//! place), `bash echo DENYME` — refused by the recording hook — `bash echo AFTER`, `submit`.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::adapters::claude_transcripts::CLAUDE_CODE;
use council_hooks::adapters::junie_record::JUNIE_STATE;
use council_hooks::project;
use council_hooks::refusal::{self, Verdict};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

const PHRASE: &str = "BLOCKED by the AI Council KB-first gate";
const PROJECT: &str = "p-gate";
const RECORD: &str = include_str!("transcripts/junie/state.json");
const ASKED: &str = include_str!("transcripts/junie/asked.json");
const SAID: &str = include_str!("transcripts/junie/said.json");
const UNASKED: &str = include_str!("transcripts/junie/unasked.json");
const BEFORE_BASH: &str = include_str!("payloads/junie/before-bash.json");
const PREFIX: &[u8] = b"mcp_ai-council_";
/// The tools the gate counts as questions to the base.
const TOOLS: &[&str] = &[
    "list_knowledge",
    "get_knowledge",
    "brief_me_on",
    "ask_question",
];
/// The refused shell call, the knowledge call, the shell call after them and the submission, by the
/// model's own ids.
const REFUSED_CALL: &str = "call_3";
const KB_CALL: &str = "call_2";
const LAST_CALL: &str = "call_4";
const SUBMIT: &str = "call_5";
/// How many steps of the record stand before the knowledge call and before the refused call.
const BEFORE_KB: usize = 2;
const BEFORE_REFUSAL: usize = 3;
const SESSION: &str = "session-261210-141650-a1b2";

struct Stand {
    sandbox: Sandbox,
    checkout: PathBuf,
    junie: PathBuf,
}

/// A checkout known to Council as `PROJECT`, Council's MCP server registered in Junie's
/// `mcp/mcp.json` as the installer writes it (the stdio bridge).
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
    let junie = PathBuf::from(sandbox.var("HOME")).join(".junie");
    write_registration(&junie);
    Stand {
        sandbox,
        checkout,
        junie,
    }
}

fn write_registration(junie: &Path) {
    fs::create_dir_all(junie.join("mcp")).unwrap();
    fs::write(
        junie.join("mcp/mcp.json"),
        json!({"mcpServers": {"ai-council": {
            "command": "/home/user/.claude/hooks/ai-council-bin/council-hooks",
            "args": ["mcp-bridge"],
        }}})
        .to_string(),
    )
    .unwrap();
}

/// Where Junie keeps the state of `session`: a folder named after the session itself.
fn record_path(stand: &Stand, session: &str) -> PathBuf {
    stand
        .junie
        .join("sessions")
        .join(session)
        .join("state.json")
}

/// The record as the hook of an early call finds it: the issue and the first `steps` steps after it.
fn up_to(record: &str, steps: usize) -> String {
    let mut state: Value = serde_json::from_str(record).unwrap();
    let blob: Value =
        serde_json::from_str(state["event"]["agentEvent"]["blob"].as_str().unwrap()).unwrap();
    let observed = blob["lastAgentState"]["observations"].as_array().unwrap();
    let mut cut = blob.clone();
    cut["lastAgentState"]["observations"] = Value::Array(observed[..=steps].to_vec());
    state["event"]["agentEvent"]["blob"] = json!(cut.to_string());
    state.to_string()
}

fn shell(command: &str) -> Value {
    json!({"command": command})
}

fn payload(stand: &Stand, fixture: &str, session: &str, id: &str, input: &Value) -> String {
    let mut payload: Value = serde_json::from_str(fixture).unwrap();
    payload["session_id"] = json!(session);
    payload["cwd"] = json!(stand.junie.display().to_string());
    payload["project_path"] = json!(stand.checkout.display().to_string());
    payload["tool_input"] = input.clone();
    payload["tool_use_id"] = json!(id);
    payload.to_string()
}

/// The gate's answer to a shell call `id` with `input`, the record standing as it is.
fn ask_gate(stand: &Stand, session: &str, id: &str, input: &Value) -> String {
    let stdin = payload(stand, BEFORE_BASH, session, id, input);
    let output = stand.sandbox.hook(&["--agent", "junie", "kb-gate"], &stdin);
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    stdout(&output)
}

fn gate(stand: &Stand, record: &str, session: &str, id: &str, input: &Value) -> String {
    let path = record_path(stand, session);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, record).unwrap();
    ask_gate(stand, session, id, input)
}

/// Junie reads a refusal only as `hookSpecificOutput.permissionDecision`.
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

fn read_report() -> Value {
    shell("cat reporting/service.py")
}

#[test]
fn a_read_of_code_before_any_question_is_refused_under_the_payload_s_call() {
    let stand = stand();
    let record = up_to(RECORD, BEFORE_KB);
    let answer = gate(&stand, &record, SESSION, LAST_CALL, &read_x());
    assert!(reason(&answer).contains(PHRASE), "{answer}");
    let log = log(&stand);
    assert!(log.contains(&format!("call {LAST_CALL})")), "{log}");
}

/// A call of Council that is not a question to the base opens nothing: the gate counts the knowledge
/// tools' calls, not every call of the server.
#[test]
fn a_call_of_the_base_that_asks_nothing_opens_nothing() {
    let line = UNASKED.as_bytes();
    assert_eq!((JUNIE_STATE.kb_calls)(line, PREFIX, TOOLS), 0);
    assert!((JUNIE_STATE.kb_inputs)(line, PREFIX, TOOLS).is_empty());
    let stand = stand();
    let record = up_to(UNASKED, BEFORE_REFUSAL);
    let said = reason(&gate(&stand, &record, SESSION, KB_CALL, &read_x()));
    assert!(said.contains(PHRASE), "{said}");
}

#[test]
fn a_question_opens_its_place() {
    let stand = stand();
    let record = up_to(ASKED, BEFORE_REFUSAL);
    assert_eq!(
        gate(
            &stand,
            &record,
            "session-261210-141650-a1b3",
            KB_CALL,
            &read_x()
        ),
        ""
    );
}

#[test]
fn a_question_about_another_place_does_not_open_this_one() {
    let stand = stand();
    let record = up_to(ASKED, BEFORE_REFUSAL);
    let said = reason(&gate(
        &stand,
        &record,
        "session-261210-141650-a1b4",
        KB_CALL,
        &read_report(),
    ));
    assert!(said.contains(PHRASE), "{said}");
    assert!(said.contains("once"), "the question was counted: {said}");
}

/// The record of another session tells nothing about this one: the gate finds the record by the
/// payload's `session_id`, and a session whose record is not there has asked nothing.
#[test]
fn the_record_is_found_by_the_payload_s_session() {
    let stand = stand();
    let record = up_to(ASKED, BEFORE_REFUSAL);
    assert_eq!(
        gate(
            &stand,
            &record,
            "session-261210-141650-a1b5",
            KB_CALL,
            &read_x()
        ),
        ""
    );
    let other = reason(&ask_gate(
        &stand,
        "session-261210-141650-a1b6",
        KB_CALL,
        &read_x(),
    ));
    assert!(other.contains(PHRASE), "{other}");
}

/// `JUNIE_HOME` is the `.junie` folder itself, and Junie reads it over the person's home: a record
/// there is read, and the one the sandbox's home holds is not.
#[test]
fn the_record_is_found_under_junie_home() {
    let mut stand = stand();
    let elsewhere = stand.sandbox.path().join("elsewhere/.junie");
    write_registration(&elsewhere);
    let path = elsewhere.join("sessions").join(SESSION).join("state.json");
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, up_to(ASKED, BEFORE_REFUSAL)).unwrap();
    stand
        .sandbox
        .set("JUNIE_HOME", &elsewhere.display().to_string());
    assert_eq!(ask_gate(&stand, SESSION, KB_CALL, &read_x()), "");
    fs::remove_file(&path).unwrap();
    let unknown = reason(&ask_gate(&stand, SESSION, KB_CALL, &read_x()));
    assert!(unknown.contains(PHRASE), "{unknown}");
}

#[test]
fn without_council_s_mcp_server_the_gate_lets_the_call_through() {
    let stand = stand();
    fs::remove_file(stand.junie.join("mcp/mcp.json")).unwrap();
    let record = up_to(RECORD, BEFORE_KB);
    assert_eq!(gate(&stand, &record, SESSION, LAST_CALL, &read_x()), "");
}

/// The record counts the knowledge calls of the steps it holds, and only those of the base.
#[test]
fn a_call_of_the_base_is_counted_with_what_it_was_asked() {
    let line = RECORD.as_bytes();
    assert_eq!((JUNIE_STATE.kb_calls)(line, PREFIX, TOOLS), 1);
    assert_eq!(
        (JUNIE_STATE.kb_inputs)(line, PREFIX, TOOLS),
        vec![json!({"tags": "hk-index"})]
    );
    // control: the same record read as Claude Code's holds no call of the base at all
    assert_eq!((CLAUDE_CODE.kb_calls)(line, b"mcp__ai-council__", TOOLS), 0);
    let record: Value = serde_json::from_str(RECORD).unwrap();
    assert!((CLAUDE_CODE.result)(&record, KB_CALL).is_none());
}

/// The refused step's own result is the witness: Junie marks it failed and keeps the hook's reason.
#[test]
fn a_refusal_reaches_the_witness_and_a_call_that_ran_is_lost() {
    let stand = stand();
    let path = record_path(&stand, SESSION);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, RECORD).unwrap();
    let probe = "PROBE-DENY-REASON the base was not asked about this place";
    assert!(RECORD.contains(probe), "the fixture's refusal moved");
    assert_eq!(
        refusal::witness(&path, REFUSED_CALL, probe, &JUNIE_STATE),
        Verdict::Arrived
    );
    assert_eq!(
        refusal::witness(&path, REFUSED_CALL, PHRASE, &JUNIE_STATE),
        Verdict::Lost
    );
    assert_eq!(
        refusal::witness(&path, LAST_CALL, probe, &JUNIE_STATE),
        Verdict::Lost
    );
    assert_eq!(
        refusal::witness(&path, SUBMIT, probe, &JUNIE_STATE),
        Verdict::Lost
    );
    assert_eq!(
        refusal::witness(&path, "call_not_there", probe, &JUNIE_STATE),
        Verdict::Unknown
    );
}

/// A refusal of Council's own opens with its provenance header, and the phrase stands past it; Junie
/// records the reason as it is handed over. The refusal is the fixture's own, its reason turned into
/// Council's shape.
#[test]
fn a_refusal_with_council_s_header_is_witnessed() {
    let stand = stand();
    let path = record_path(&stand, SESSION);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    let council = format!(
        "{} — not Bash output]\\\\nThis message was produced by …\\\\n\\\\n{PHRASE}: ask first",
        refusal::NOTICE_OPENING
    );
    let probe = "PROBE-DENY-REASON the base was not asked about this place";
    fs::write(&path, RECORD.replace(probe, &council)).unwrap();
    assert_eq!(
        refusal::witness(&path, REFUSED_CALL, PHRASE, &JUNIE_STATE),
        Verdict::Arrived
    );
}

/// A call that ran and answered in Council's very words was not refused: Junie marks a refused step
/// `failed`, and a result without it is the tool's answer.
#[test]
fn a_call_that_ran_is_not_a_refusal_whatever_its_answer_says() {
    let mut record: Value = serde_json::from_str(RECORD).unwrap();
    let blob: Value =
        serde_json::from_str(record["event"]["agentEvent"]["blob"].as_str().unwrap()).unwrap();
    let mut blob = blob;
    let mut observations = blob["lastAgentState"]["observations"].clone();
    let steps = observations.as_array_mut().unwrap();
    steps[5]["records"][0]["result"]["content"] = json!(format!("{PHRASE}: not this"));
    steps[5]["records"][0]["result"]["failed"] = json!(false);
    blob["lastAgentState"]["observations"] = observations;
    record["event"]["agentEvent"]["blob"] = json!(blob.to_string());
    let stand = stand();
    let path = record_path(&stand, SESSION);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, record.to_string()).unwrap();
    assert_eq!(
        refusal::witness(&path, LAST_CALL, PHRASE, &JUNIE_STATE),
        Verdict::Lost,
        "a result that names the phrase but was not failed is the tool's answer"
    );
}

/// Recall counts the agent's own text and reasoning — not the person's issue, nor what a tool
/// answered.
#[test]
fn the_agent_s_own_words_are_read_and_the_person_s_are_not() {
    let record: Value = serde_json::from_str(SAID).unwrap();
    let said = JUNIE_STATE.own_words.unwrap()(&record);
    assert_eq!(said.match_indices("graphwalker").count(), 5, "{said}");
    assert!(
        !said.contains("PROBE-MCP-ANSWER"),
        "a tool's answer is not the agent's words: {said}"
    );
    let issue: Value = serde_json::from_str(&up_to(SAID, 0)).unwrap();
    let said = JUNIE_STATE.own_words.unwrap()(&issue);
    assert_eq!(said.match_indices("graphwalker").count(), 0, "{said}");
}

#[test]
fn a_record_is_found_by_the_session_and_nowhere_else() {
    let stand = stand();
    let env = stand.sandbox.env();
    let located = JUNIE_STATE.located.unwrap();
    let path = record_path(&stand, SESSION);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, RECORD).unwrap();
    assert_eq!(
        located(&env, SESSION).as_deref(),
        Some(&*path.display().to_string())
    );
    assert!(located(&env, "../elsewhere").is_none());
    assert!(located(&env, "session-not-there").is_none());
}
