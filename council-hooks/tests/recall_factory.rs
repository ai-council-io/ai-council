//! Recall in Factory Droid (`recall-trigger`), on the session record Droid 1.25.0 wrote itself on a fake
//! model that said reasoning, text and a call in one message (`tests/transcripts/factory-droid/said.jsonl`,
//! 2026-12-09, HK-7.38 part 2b; sandbox paths made neutral). The person's prompt names
//! `LedgerDroidProbe` six times; the agent says it four times in its first message (twice in a
//! `thinking` block, twice in `text`) before `FIRST`, once more before `SECOND`, and nothing before the
//! third call.
//!
//! Droid hands its model nothing a hook puts beside a call before it runs, so the recollection is
//! queued for the drain and arrives as the refusal of the next call — the path a file's knowledge
//! takes in Droid (part 2a). The hook chooses it from the agent's channels, never from its name.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::adapters;
use council_hooks::adapters::claude_transcripts::CLAUDE_CODE;
use council_hooks::adapters::factory_record::FACTORY_DROID;
use council_hooks::functions::{standing, Function, State};
use council_hooks::recall_count::branch_words;
use council_hooks::recall_state::{read, Candidate, Files, Settings};
use council_hooks::transcript::Form;
use serde_json::{json, Value};
use support::council::Council;
use support::{stdout, Sandbox};

const RECORD: &str = include_str!("transcripts/factory-droid/said.jsonl");
const COMPACTED: &str = include_str!("transcripts/factory-droid/compacted.jsonl");
const BEFORE_EXECUTE: &str = include_str!("payloads/factory-droid/before-execute.json");
const SESSION: &str = "s-droid-recall";
const PROJECT: &str = "p-1";
const TERM: &str = "LedgerDroidProbe";
const FQN: &str = "knowledge/note/1ed9e7d401ed9e7d401ed9e7d401ed9e";
/// Droid's ids of the first two calls, in the record's order.
const FIRST: &str = "call_a8c491ad69b74b09_0";
const SECOND: &str = "call_55869d96c1cd222a_0";
/// The sentence a hand-over is recognised by (`drain::PHRASE`).
const HANDOVER: &str = "was not run yet — this session is receiving";

/// The record's lines through the `tool_use` of `call` — as a hook of that call finds it: Droid writes
/// the call, with the message's own words, before its hooks run.
fn through(call: &str) -> String {
    let mut kept = Vec::new();
    for line in RECORD.lines() {
        kept.push(line);
        if line.contains(&format!("\"type\":\"tool_use\",\"id\":\"{call}\"")) {
            return format!("{}\n", kept.join("\n"));
        }
    }
    panic!("{call} has no tool_use in the record");
}

/// Droid's own line for a compaction, as it wrote it.
fn compaction_line() -> &'static str {
    COMPACTED
        .lines()
        .find(|line| line.contains("\"type\":\"compaction_state\""))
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
    let record = dir.path().join("session.jsonl");
    fs::write(&record, text).unwrap();
    read(&record, &Files::of(dir.path(), PROJECT), &settings(form))
        .expect("the record reads")
        .candidates
}

/// The record's `message` records.
fn messages() -> Vec<Value> {
    RECORD
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .filter(|record: &Value| record["type"] == "message")
        .collect()
}

/// How often `TERM` stands in the `kind` blocks (`text`, `thinking`) of a message record.
fn uses(record: &Value, kind: &str) -> usize {
    let blocks = record["message"]["content"].as_array().cloned();
    blocks
        .unwrap_or_default()
        .iter()
        .filter(|b| b["type"] == kind)
        .map(|b| b[kind].as_str().unwrap_or("").matches(TERM).count())
        .sum()
}

/// The message record that holds `call`.
fn of_call(messages: &[Value], call: &str) -> Value {
    let id = format!("\"id\":\"{call}\"");
    let found = messages.iter().find(|m| m.to_string().contains(&id));
    found.unwrap().clone()
}

#[test]
fn the_record_says_the_term_where_these_tests_count_it() {
    let messages = messages();
    let person: usize = messages
        .iter()
        .filter(|m| m["message"]["role"] == "user")
        .map(|m| uses(m, "text"))
        .sum();
    assert_eq!(person, 6);
    let first = of_call(&messages, FIRST);
    assert_eq!(first["message"]["role"], "assistant");
    assert_eq!((uses(&first, "thinking"), uses(&first, "text")), (2, 2));
    assert_eq!(uses(&of_call(&messages, SECOND), "text"), 1);
}

#[test]
fn a_term_droid_s_agent_said_five_times_in_its_reasoning_and_text_is_offered() {
    let got = candidates(&through(SECOND), &FACTORY_DROID);
    assert_eq!(
        got,
        vec![Candidate {
            key: TERM.to_lowercase(),
            uses: 5,
            spelling: TERM.to_owned()
        }],
        "two in thinking and two in text of the first message, one in the second; none of the person's six"
    );
}

#[test]
fn four_uses_of_the_agent_s_own_are_below_the_threshold_whatever_the_person_said() {
    assert_eq!(candidates(&through(FIRST), &FACTORY_DROID), vec![]);
}

#[test]
fn droid_s_compaction_ends_the_tally() {
    let compacted = format!("{}{}\n", through(SECOND), compaction_line());
    assert_eq!(candidates(&compacted, &FACTORY_DROID), vec![]);
}

#[test]
fn claude_code_s_form_finds_no_words_of_the_agent_in_droid_s_record() {
    assert_eq!(candidates(&through(SECOND), &CLAUDE_CODE), vec![]);
}

struct Stand {
    sandbox: Sandbox,
    council: Council,
    checkout: PathBuf,
    root: PathBuf,
    record: PathBuf,
}

/// A Council whose base answers `TERM` with an entry, and whose rulebook is empty.
fn council() -> (Council, String) {
    let similar = json!({"results": [{"title": "Ledger droid probe", "fqn":
        format!("{PROJECT}::{FQN}")}]})
    .to_string();
    let route = format!("GET /api/v1/projects/{PROJECT}/knowledge-similar");
    let rules = json!({"text": "", "versions": [], "person_has_limits": false}).to_string();
    Council::serve(&[
        (&route, &similar),
        ("POST /mcp/hooks/project-rules", &rules),
    ])
}

/// A checkout known to Council as `PROJECT`, and `council()`.
fn stand() -> Stand {
    let (council, url) = council();
    let mut sandbox = Sandbox::new();
    for (name, value) in [
        ("AI_COUNCIL_URL", url.clone()),
        ("AI_COUNCIL_MCP_URL", format!("{url}/mcp")),
        ("AI_COUNCIL_API_TOKEN", "aic_test".to_owned()),
        ("AI_COUNCIL_RETRIES", "0".to_owned()),
    ] {
        sandbox.set(name, &value);
    }
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let checkout = sandbox.path().join("proj");
    fs::create_dir_all(&checkout).unwrap();
    let cache = council_hooks::project::resolution_file(&root, &checkout, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(&cache, PROJECT).unwrap();
    let record = sandbox.path().join(".factory/sessions/-work-cwd");
    fs::create_dir_all(&record).unwrap();
    Stand {
        sandbox,
        council,
        checkout,
        root,
        record: record.join(format!("{SESSION}.jsonl")),
    }
}

impl Stand {
    /// `hook`'s answer as `agent` to the recorded shell call `command`, the record standing through
    /// `call`.
    fn run(&self, (agent, hook): (&str, &str), call: &str, command: &str) -> String {
        fs::write(&self.record, through(call)).unwrap();
        let mut payload: Value = serde_json::from_str(BEFORE_EXECUTE).unwrap();
        payload["session_id"] = json!(SESSION);
        payload["cwd"] = json!(self.checkout.display().to_string());
        payload["transcript_path"] = json!(self.record.display().to_string());
        payload["tool_input"] = json!({"command": command, "riskLevel": "low", "summary": "echo"});
        let output = self
            .sandbox
            .hook(&["--agent", agent, hook], &payload.to_string());
        assert_eq!(output.status.code(), Some(0), "{output:?}");
        stdout(&output)
    }

    fn queue(&self) -> PathBuf {
        self.root.join(SESSION).join("pending-delivery")
    }

    fn queued(&self) -> Vec<String> {
        items(&self.queue())
    }

    fn log(&self) -> String {
        fs::read_to_string(self.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default()
    }
}

/// The queue's items: what a drain would carry.
fn items(queue: &Path) -> Vec<String> {
    let mut names: Vec<String> = fs::read_dir(queue)
        .map(|entries| {
            entries
                .flatten()
                .filter(|e| e.path().is_file())
                .map(|e| e.file_name().to_string_lossy().into_owned())
                .filter(|n| !n.starts_with('.'))
                .collect()
        })
        .unwrap_or_default();
    names.sort();
    names
}

fn says_the_recollection(text: &str) -> bool {
    text.contains(&format!("[Recall] You have used \"{TERM}\" 5 times"))
        && text.contains(&format!("get_knowledge(\"{FQN}\")"))
}

#[test]
fn droid_s_recollection_is_queued_not_said_beside_a_call_that_carries_nothing() {
    let stand = stand();
    let answer = stand.run(("factory-droid", "recall-trigger"), SECOND, "echo two");
    assert!(
        !says_the_recollection(&answer),
        "Droid hands its model nothing said beside a call before it runs: {answer}"
    );
    let queued = stand.queued();
    assert_eq!(queued.len(), 1, "{queued:?}\n{}", stand.log());
    let text = fs::read_to_string(stand.queue().join(&queued[0])).unwrap();
    assert!(says_the_recollection(&text), "{text}");
    assert!(
        stand
            .council
            .wait_for(&format!("GET /api/v1/projects/{PROJECT}/knowledge-similar"))
            .is_some(),
        "the base was asked"
    );
}

#[test]
fn the_next_call_hands_droid_s_queued_recollection_over_as_its_refusal() {
    let stand = stand();
    stand.run(("factory-droid", "recall-trigger"), SECOND, "echo two");
    let answer = stand.run(("factory-droid", "deliver-to-agent"), SECOND, "echo two");
    let out: Value = serde_json::from_str(answer.trim()).unwrap_or(Value::Null);
    let decision = &out["hookSpecificOutput"];
    assert_eq!(decision["permissionDecision"], "deny", "{answer}");
    let reason = decision["permissionDecisionReason"].as_str().unwrap_or("");
    assert!(
        says_the_recollection(reason) && reason.contains(HANDOVER),
        "{reason}"
    );
    assert!(stand.queued().is_empty(), "{:?}", stand.queued());
}

/// What a person reads about Droid: with the recollection handed over by refusal, its knowledge about
/// files works whole.
#[test]
fn droid_s_knowledge_about_files_works_whole_with_recall() {
    let lacks: Vec<(String, _, String)> = adapters::lacks("factory-droid")
        .iter()
        .map(|(hook, gap, why)| ((*hook).to_owned(), *gap, (*why).to_owned()))
        .collect();
    let files = standing(&lacks, true)
        .into_iter()
        .find(|it| it.function == Function::FileKnowledge)
        .unwrap();
    assert_eq!(files.state, State::Works, "{files:?}");
}
