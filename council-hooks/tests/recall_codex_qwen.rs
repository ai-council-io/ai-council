//! Recall in Codex CLI and Qwen Code (`recall-trigger`), on the records each wrote itself on a fake
//! model that answered reasoning, text and a call in one turn (`tests/transcripts/codex/rollout-said.jsonl`
//! Codex 0.175.0, `qwen-code/chat-said.jsonl` Qwen Code 0.25.0; 2026-12-10, HK-7.42).
//!
//! In both records the person's prompt names `SettlementLedgerProbe` six times and the notes file the
//! agent reads answers with it once; the agent says it four times in its first turn (twice in its
//! reasoning, twice in its text) before `call_1`, once more before `call_2`, and never in a call's
//! arguments. A hook that counted the person's words or a tool's output would offer it a turn early.
//!
//! Codex records the agent's words as a `reasoning` item and an assistant `message` (an `output_text`
//! content), Qwen Code as the `text` parts of an `assistant` record (`thought: true` for its
//! reasoning); the counter reads them through the record's form, so the hook knows no agent.

mod support;

use std::fs;
use std::path::PathBuf;

use council_hooks::adapters::claude_transcripts::{CLAUDE_CODE, CODEX, QWEN_CODE};
use council_hooks::recall_count::branch_words;
use council_hooks::recall_state::{read, Candidate, Files, Settings};
use council_hooks::transcript::Form;
use serde_json::{json, Value};
use support::council::Council;
use support::{stdout, Sandbox};

const CODEX_RECORD: &str = include_str!("transcripts/codex/rollout-said.jsonl");
const QWEN_RECORD: &str = include_str!("transcripts/qwen-code/chat-said.jsonl");
const CODEX_COMPACTED: &str = include_str!("transcripts/codex/rollout-compacted.jsonl");
const QWEN_COMPRESSED: &str = include_str!("transcripts/qwen-code/chat-compressed.jsonl");
const CODEX_CALL: &str = include_str!("payloads/codex/before-shell.json");
const QWEN_CALL: &str = include_str!("payloads/qwen-code/before-shell.json");
const TERM: &str = "SettlementLedgerProbe";
const PROJECT: &str = "p-1";

/// How much of each record stood when the agent ran the PreToolUse hook of `call_1` (the fourth use of
/// the term in the agent's own words) and of `call_2` (the fifth), as the probe's hook copied it.
const CODEX_AT_CALL_1: usize = 15;
const CODEX_AT_CALL_2: usize = 22;
const QWEN_AT_CALL_1: usize = 4;
const QWEN_AT_CALL_2: usize = 8;

fn lines(record: &str, n: usize) -> String {
    let kept: Vec<&str> = record.lines().take(n).collect();
    format!("{}\n", kept.join("\n"))
}

/// The agent's own line for a compaction, as that agent wrote it in another recorded session.
fn compaction_line(record: &str, marker: &str) -> String {
    record
        .lines()
        .find(|line| line.contains(marker))
        .expect("the recorded session holds a compaction")
        .to_owned()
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
    let record = dir.path().join("record.jsonl");
    fs::write(&record, text).unwrap();
    read(&record, &Files::of(dir.path(), PROJECT), &settings(form))
        .expect("the record reads")
        .candidates
}

fn the_term_five_times() -> Vec<Candidate> {
    vec![Candidate {
        key: TERM.to_lowercase(),
        uses: 5,
        spelling: TERM.to_owned(),
    }]
}

#[test]
fn the_codex_record_s_lines_are_where_these_tests_cut_it() {
    let lines: Vec<&str> = CODEX_RECORD.lines().collect();
    let record = |n: usize| -> Value { serde_json::from_str(lines[n - 1]).unwrap() };
    let uses = |value: &Value| value.as_str().unwrap_or("").matches(TERM).count();
    let said = |value: &Value| -> usize {
        value["payload"]["content"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|part| uses(&part["text"]))
            .sum()
    };
    assert_eq!(record(8)["payload"]["role"], "user");
    assert_eq!(uses(&record(8)["payload"]["content"][0]["text"]), 6);
    assert_eq!(record(11)["payload"]["type"], "reasoning");
    assert_eq!(said(&record(11)), 2);
    assert_eq!(record(13)["payload"]["type"], "message");
    assert_eq!(record(13)["payload"]["role"], "assistant");
    assert_eq!(said(&record(13)), 2);
    assert_eq!(record(14)["payload"]["call_id"], "call_1");
    assert!(record(17)["payload"]["output"]
        .as_str()
        .unwrap_or("")
        .contains(TERM));
    assert_eq!(said(&record(20)), 1);
    assert_eq!(record(21)["payload"]["call_id"], "call_2");
}

#[test]
fn the_qwen_record_s_lines_are_where_these_tests_cut_it() {
    let lines: Vec<&str> = QWEN_RECORD.lines().collect();
    let record = |n: usize| -> Value { serde_json::from_str(lines[n - 1]).unwrap() };
    let uses = |value: &Value| value.as_str().unwrap_or("").matches(TERM).count();
    let said = |value: &Value| -> usize {
        value["message"]["parts"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|part| uses(&part["text"]))
            .sum()
    };
    assert_eq!(record(1)["type"], "user");
    assert_eq!(uses(&record(1)["message"]["parts"][0]["text"]), 6);
    assert_eq!(record(4)["type"], "assistant");
    assert_eq!(record(4)["message"]["parts"][0]["thought"], true);
    assert_eq!(said(&record(4)), 4);
    assert_eq!(record(6)["type"], "tool_result");
    assert!(
        record(6)["message"]["parts"][0]["functionResponse"]["response"]["output"]
            .as_str()
            .unwrap_or("")
            .contains(TERM)
    );
    assert_eq!(said(&record(8)), 1);
}

#[test]
fn four_uses_of_codex_s_own_are_below_the_threshold_whatever_the_person_and_the_tools_said() {
    assert_eq!(
        candidates(&lines(CODEX_RECORD, CODEX_AT_CALL_1), &CODEX),
        vec![]
    );
    assert_eq!(
        candidates(&lines(CODEX_RECORD, CODEX_AT_CALL_2), &CODEX),
        the_term_five_times(),
        "four in the reasoning and the text of the first turn, one in the second"
    );
}

#[test]
fn four_uses_of_qwen_s_own_are_below_the_threshold_whatever_the_person_and_the_tools_said() {
    assert_eq!(
        candidates(&lines(QWEN_RECORD, QWEN_AT_CALL_1), &QWEN_CODE),
        vec![]
    );
    assert_eq!(
        candidates(&lines(QWEN_RECORD, QWEN_AT_CALL_2), &QWEN_CODE),
        the_term_five_times()
    );
}

#[test]
fn codex_s_compaction_ends_the_tally() {
    let line = compaction_line(CODEX_COMPACTED, "\"type\":\"compacted\"");
    let applied = format!("{}{line}\n", lines(CODEX_RECORD, CODEX_AT_CALL_2));
    assert_eq!(candidates(&applied, &CODEX), vec![]);
}

#[test]
fn qwen_s_compaction_ends_the_tally() {
    let line = compaction_line(QWEN_COMPRESSED, "chat_compression");
    let applied = format!("{}{line}\n", lines(QWEN_RECORD, QWEN_AT_CALL_2));
    assert_eq!(candidates(&applied, &QWEN_CODE), vec![]);
}

#[test]
fn neither_form_finds_the_other_agent_s_words() {
    assert_eq!(
        candidates(&lines(CODEX_RECORD, CODEX_AT_CALL_2), &QWEN_CODE),
        vec![]
    );
    assert_eq!(
        candidates(&lines(QWEN_RECORD, QWEN_AT_CALL_2), &CODEX),
        vec![]
    );
    assert_eq!(
        candidates(&lines(CODEX_RECORD, CODEX_AT_CALL_2), &CLAUDE_CODE),
        vec![]
    );
    assert_eq!(
        candidates(&lines(QWEN_RECORD, QWEN_AT_CALL_2), &CLAUDE_CODE),
        vec![]
    );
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
    /// Where this agent keeps the record of `session`: Codex's rollout and Qwen Code's chat.
    fn record_path(&self, agent: &str, session: &str) -> PathBuf {
        let home = PathBuf::from(self.sandbox.var("HOME"));
        if agent == "codex" {
            home.join(".codex/sessions/2026/12/10")
                .join(format!("rollout-2026-12-10T15-27-41-{session}.jsonl"))
        } else {
            home.join(".qwen/projects/-work-cwd/chats")
                .join(format!("{session}.jsonl"))
        }
    }

    /// The hook's answer to the agent's recorded shell call, on the record cut at `text`.
    fn recall(&self, agent: &str, payload: &str, text: &str) -> String {
        let mut doc: Value = serde_json::from_str(payload).unwrap();
        let session = doc["session_id"].as_str().unwrap().to_owned();
        let record = self.record_path(agent, &session);
        fs::create_dir_all(record.parent().unwrap()).unwrap();
        fs::write(&record, text).unwrap();
        doc["cwd"] = json!(self.checkout.display().to_string());
        doc["transcript_path"] = json!(record.display().to_string());
        let output = self
            .sandbox
            .hook(&["--agent", agent, "recall-trigger"], &doc.to_string());
        assert_eq!(output.status.code(), Some(0), "{output:?}");
        stdout(&output)
    }

    /// The `hookSpecificOutput.additionalContext` the agent's model is handed.
    fn context(&self, answer: &str) -> String {
        let out: Value = serde_json::from_str(answer.trim()).unwrap_or_else(|_| {
            let log = fs::read_to_string(self.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE"))
                .unwrap_or_default();
            panic!("not JSON: {answer:.300}\nhook log:\n{log}")
        });
        out["hookSpecificOutput"]["additionalContext"]
            .as_str()
            .unwrap_or_default()
            .to_owned()
    }
}

#[test]
fn the_recollection_reaches_codex_s_model_beside_the_call() {
    let stand = stand();
    let answer = stand.recall("codex", CODEX_CALL, &lines(CODEX_RECORD, CODEX_AT_CALL_2));
    let said = stand.context(&answer);
    assert!(
        said.contains(&format!("[Recall] You have used \"{TERM}\" 5 times"))
            && said.contains("get_knowledge(\"knowledge/note/5e771e7e5e771e7e5e771e7e5e771e7e\")"),
        "a hookSpecificOutput.additionalContext, the form Codex hands its model: {answer}"
    );
    let asked = stand
        .council
        .wait_for(&format!("GET /api/v1/projects/{PROJECT}/knowledge-similar"))
        .expect("the base was asked");
    assert!(asked.line.contains(&format!("q={TERM}")), "{}", asked.line);
}

#[test]
fn the_recollection_reaches_qwen_s_model_beside_the_call() {
    let stand = stand();
    let answer = stand.recall("qwen-code", QWEN_CALL, &lines(QWEN_RECORD, QWEN_AT_CALL_2));
    let said = stand.context(&answer);
    assert!(
        said.contains(&format!("[Recall] You have used \"{TERM}\" 5 times"))
            && said.contains("get_knowledge(\"knowledge/note/5e771e7e5e771e7e5e771e7e5e771e7e\")"),
        "a hookSpecificOutput.additionalContext, the form Qwen Code hands its model: {answer}"
    );
}
