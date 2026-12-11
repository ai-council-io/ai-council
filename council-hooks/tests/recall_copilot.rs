//! Recall in GitHub Copilot CLI (`recall-trigger`), on the session record Copilot 1.0.118 wrote itself
//! on a fake model that said text, reasoning and a call in one message
//! (`tests/transcripts/copilot-cli/events-said.jsonl`, 2026-12-04, HK-7.37 part 2c). In the record the
//! person's prompt names `SettlementLedgerProbe` six times; the agent says it four times in its first
//! message (twice in `content`, twice in `reasoningText`) before `call_0`, once more before `call_1`,
//! and nothing before `call_2`.
//!
//! Copilot writes the agent's own words as `assistant.message` — `content` and `reasoningText` — and a
//! compaction as `session.compaction_complete`; the counter reads both through the record's form, so
//! the hook knows no agent.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::adapters;
use council_hooks::adapters::claude_transcripts::CLAUDE_CODE;
use council_hooks::adapters::copilot_record::COPILOT_CLI;
use council_hooks::functions::{standing, Function, State};
use council_hooks::recall_count::branch_words;
use council_hooks::recall_state::{read, Candidate, Files, Settings};
use council_hooks::transcript::Form;
use serde_json::{json, Value};
use support::council::Council;
use support::{stdout, Sandbox};

const RECORD: &str = include_str!("transcripts/copilot-cli/events-said.jsonl");
const COMPACTED: &str = include_str!("transcripts/copilot-cli/events-compacted.jsonl");
const BEFORE_BASH: &str = include_str!("payloads/copilot-cli/before-bash.json");
const SESSION: &str = "00000000-0000-4000-8000-000000000144";
const PROJECT: &str = "p-1";
const TERM: &str = "SettlementLedgerProbe";

/// How much of `RECORD` stood when Copilot ran the PreToolUse hook of `call_0` (its start, line 14) and
/// of `call_1` (line 24).
const AT_CALL_0: usize = 14;
const AT_CALL_1: usize = 24;

fn lines(n: usize) -> String {
    let kept: Vec<&str> = RECORD.lines().take(n).collect();
    format!("{}\n", kept.join("\n"))
}

/// Copilot's own line for a compaction that applied, as it wrote it.
fn compaction_line() -> &'static str {
    COMPACTED
        .lines()
        .find(|line| line.contains("\"type\":\"session.compaction_complete\""))
        .expect("the compacted record holds a compaction")
}

fn settings(form: &'static Form) -> Settings {
    Settings {
        threshold: 5,
        met_window: 50,
        version: "v".into(),
        branch: branch_words("main"),
        compaction: form.compaction,
        own_words: form
            .own_words
            .expect("the form reads the agent's own words"),
    }
}

/// What the engine offers after reading `text` as the record, with a fresh state.
fn candidates(text: &str, form: &'static Form) -> Vec<Candidate> {
    let dir = tempfile::tempdir().unwrap();
    let record = dir.path().join("events.jsonl");
    fs::write(&record, text).unwrap();
    read(&record, &Files::of(dir.path(), PROJECT), &settings(form))
        .expect("the record reads")
        .candidates
}

#[test]
fn the_record_s_lines_are_where_these_tests_cut_it() {
    let lines: Vec<&str> = RECORD.lines().collect();
    let starts = |line: &str, call: &str| {
        line.contains("\"type\":\"tool.execution_start\"")
            && line.contains(&format!("\"toolCallId\":\"{call}\""))
    };
    assert!(starts(lines[AT_CALL_0 - 1], "call_0"));
    assert!(starts(lines[AT_CALL_1 - 1], "call_1"));
    let record = |n: usize| -> Value { serde_json::from_str(lines[n - 1]).unwrap() };
    let uses = |value: &Value| value.as_str().unwrap_or("").matches(TERM).count();
    let (person, first, second) = (record(8), record(13), record(23));
    assert_eq!(person["type"], "user.message");
    assert_eq!(uses(&person["data"]["content"]), 6);
    assert_eq!(first["type"], "assistant.message");
    assert_eq!(
        (
            uses(&first["data"]["content"]),
            uses(&first["data"]["reasoningText"])
        ),
        (2, 2)
    );
    assert_eq!(uses(&second["data"]["content"]), 1);
}

#[test]
fn a_term_copilot_s_agent_said_five_times_in_its_own_words_is_offered() {
    let got = candidates(&lines(AT_CALL_1), &COPILOT_CLI);
    assert_eq!(
        got,
        vec![Candidate {
            key: TERM.to_lowercase(),
            uses: 5,
            spelling: TERM.to_owned()
        }],
        "four in the first message's text and reasoning, one in the second; none of the person's six"
    );
}

#[test]
fn four_uses_of_the_agent_s_own_are_below_the_threshold_whatever_the_person_said() {
    assert_eq!(candidates(&lines(AT_CALL_0), &COPILOT_CLI), vec![]);
}

#[test]
fn copilot_s_compaction_ends_the_tally_and_a_failed_one_does_not() {
    let applied = format!("{}{}\n", lines(AT_CALL_1), compaction_line());
    assert_eq!(candidates(&applied, &COPILOT_CLI), vec![]);
    let failed = compaction_line().replace("\"success\":true", "\"success\":false");
    let kept = format!("{}{failed}\n", lines(AT_CALL_1));
    assert_eq!(candidates(&kept, &COPILOT_CLI).len(), 1);
}

#[test]
fn claude_code_s_form_finds_no_words_of_the_agent_in_copilot_s_record() {
    assert_eq!(candidates(&lines(AT_CALL_1), &CLAUDE_CODE), vec![]);
}

struct Stand {
    sandbox: Sandbox,
    council: Council,
    checkout: PathBuf,
}

/// A checkout known to Council as `PROJECT`, and a Council whose base answers `TERM` with an entry.
fn stand() -> Stand {
    let similar = json!({"results": [{"title": "Settlement ledger probe", "fqn":
        format!("{PROJECT}::knowledge/note/5e771e7e5e771e7e5e771e7e5e771e7e")}]})
    .to_string();
    let route = format!("GET /api/v1/projects/{PROJECT}/knowledge-similar");
    let (council, url) = Council::serve(&[(&route, &similar)]);
    let mut sandbox = Sandbox::new();
    let checkout = sandbox.path().join("proj");
    fs::create_dir_all(&checkout).unwrap();
    for (name, value) in [
        ("AI_COUNCIL_URL", url.clone()),
        ("AI_COUNCIL_MCP_URL", format!("{url}/mcp")),
        ("AI_COUNCIL_API_TOKEN", "aic_test".to_owned()),
        ("AI_COUNCIL_RETRIES", "0".to_owned()),
    ] {
        sandbox.set(name, &value);
    }
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let cache = council_hooks::project::resolution_file(&root, &checkout, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(&cache, PROJECT).unwrap();
    Stand {
        sandbox,
        council,
        checkout,
    }
}

impl Stand {
    fn record(&self, text: &str) {
        let path = Path::new(&self.sandbox.var("HOME"))
            .join(".copilot/session-state")
            .join(SESSION)
            .join("events.jsonl");
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    /// The hook's answer to Copilot's recorded shell call, made as `call`.
    fn recall(&self, call: &str) -> String {
        let mut payload: Value = serde_json::from_str(BEFORE_BASH).unwrap();
        payload["session_id"] = json!(SESSION);
        payload["cwd"] = json!(self.checkout.display().to_string());
        payload["tool_use_id"] = json!(call);
        payload["tool_input"] = json!({"command": "echo two"});
        let output = self.sandbox.hook(
            &["--agent", "copilot-cli", "recall-trigger"],
            &payload.to_string(),
        );
        assert_eq!(output.status.code(), Some(0), "{output:?}");
        stdout(&output)
    }
}

#[test]
fn the_recollection_reaches_copilot_s_model_beside_the_call() {
    let stand = stand();
    stand.record(&lines(AT_CALL_1));
    let answer = stand.recall("call_1");
    let out: Value = serde_json::from_str(answer.trim()).unwrap_or(Value::Null);
    let said = out["additionalContext"].as_str().unwrap_or("");
    assert!(
        said.contains(&format!("[Recall] You have used \"{TERM}\" 5 times"))
            && said.contains("get_knowledge(\"knowledge/note/5e771e7e5e771e7e5e771e7e5e771e7e\")"),
        "a top-level additionalContext, the form Copilot hands its model: {answer}"
    );
    let asked = stand
        .council
        .wait_for(&format!("GET /api/v1/projects/{PROJECT}/knowledge-similar"))
        .expect("the base was asked");
    assert!(asked.line.contains(&format!("q={TERM}")), "{}", asked.line);
}

#[test]
fn copilot_s_knowledge_about_files_works_whole_with_recall() {
    let lacks: Vec<(String, _, String)> = adapters::lacks("copilot-cli")
        .iter()
        .map(|(hook, gap, why)| ((*hook).to_owned(), *gap, (*why).to_owned()))
        .collect();
    let files = standing(&lacks, true)
        .into_iter()
        .find(|it| it.function == Function::FileKnowledge)
        .unwrap();
    assert_eq!(files.state, State::Works, "{files:?}");
}
