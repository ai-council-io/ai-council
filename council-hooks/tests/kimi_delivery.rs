//! What Council hands Kimi Code's model, on Kimi Code CLI 2.8.1's own recorded payloads
//! (`tests/payloads/kimi-code/`) and the session record it wrote itself on a fake model that said
//! reasoning, text and a call in one step (`tests/transcripts/kimi-code/said.jsonl`, 2026-12-09, HK-7.40;
//! sandbox paths made neutral).
//!
//! Kimi hands its model nothing a hook puts beside a call, and a refusal of the call 400 000 characters
//! whole (HK-7.35, part 8). So a file's knowledge and a recollection are queued whole and handed over as
//! the refusal of the next call, the road Factory Droid's and CodeBuddy's take. In `said.jsonl` the
//! person's prompt names `LedgerProbe` (Kimi records it twice: the turn's prompt and the context's
//! message); the agent says it once in its reasoning and twice in its text before `call_g0`, once more
//! before `call_g2`, and once in its last words after `call_g6`.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::adapters;
use council_hooks::adapters::claude_transcripts::CLAUDE_CODE;
use council_hooks::adapters::kimi_record::KIMI_CODE;
use council_hooks::functions::{standing, Function, State};
use council_hooks::recall_count::branch_words;
use council_hooks::recall_state::{read, Candidate, Files, Settings};
use council_hooks::transcript::Form;
use council_hooks::{delivery_key, window};
use serde_json::{json, Value};
use support::council::Council;
use support::{stdout, Sandbox};

const RECORD: &str = include_str!("transcripts/kimi-code/said.jsonl");
const COMPACTED: &str = include_str!("transcripts/kimi-code/compacted.jsonl");
const BEFORE_BASH: &str = include_str!("payloads/kimi-code/before-bash.json");
const BEFORE_READ: &str = include_str!("payloads/kimi-code/before-read.json");
const AFTER_MCP: &str = include_str!("payloads/kimi-code/after-mcp.json");
const SESSION: &str = "session_s-kimi";
const PROJECT: &str = "p-1";
const TERM: &str = "LedgerProbe";
const FQN: &str = "knowledge/note/1ed9e7d401ed9e7d401ed9e7d401ed9e";
/// The refusal's channel Council asks a render for: what it hands Claude Code for one file.
const WIDE: u64 = 180_000;
/// A render Claude Code would carry beside the call — and Kimi would lose there.
const RENDER: usize = 5_000;
/// The sentence a hand-over is recognised by (`drain::PHRASE`).
const HANDOVER: &str = "was not run yet — this session is receiving";
const ANSWER: &str = r#"<knowledge_entry fqn="p::knowledge/note/x" content_hash="h1"><content>a</content></knowledge_entry>"#;

/// The record's lines before the `tool.call` of `call` — as a hook of that call finds it: Kimi writes
/// the call after its hooks ran.
fn until(call: &str) -> String {
    let needle = format!("\"toolCallId\":\"{call}\",\"name\"");
    let lines: Vec<&str> = RECORD
        .lines()
        .take_while(|l| !l.contains(&needle))
        .collect();
    assert!(lines.len() < RECORD.lines().count(), "{call} is not called");
    format!("{}\n", lines.join("\n"))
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
    let record = dir.path().join("wire.jsonl");
    fs::write(&record, text).unwrap();
    read(&record, &Files::of(dir.path(), PROJECT), &settings(form))
        .expect("the record reads")
        .candidates
}

fn offered(uses: u64) -> Vec<Candidate> {
    vec![Candidate {
        key: TERM.to_lowercase(),
        uses,
        spelling: TERM.to_owned(),
    }]
}

#[test]
fn the_record_says_the_term_where_these_tests_count_it() {
    let said = |needle: &str| {
        RECORD
            .lines()
            .filter(|l| l.contains(needle))
            .map(|l| l.matches(TERM).count())
            .sum::<usize>()
    };
    assert_eq!(said("\"role\":\"user\""), 1, "the context's message");
    assert_eq!(said("\"type\":\"turn.prompt\""), 1, "the turn's prompt");
    assert_eq!(said("\"type\":\"think\""), 1);
    assert_eq!(said("\"part\":{\"type\":\"text\""), 4, "the agent's text");
}

#[test]
fn a_term_kimi_s_agent_said_five_times_in_its_reasoning_and_text_is_offered() {
    assert_eq!(candidates(RECORD, &KIMI_CODE), offered(5));
}

/// Four of the agent's own before `call_g2`'s call is written: one in reasoning, three in text — the
/// person's prompt, recorded twice, would make six.
#[test]
fn four_uses_of_the_agent_s_own_are_below_the_threshold() {
    assert_eq!(candidates(&until("call_g2"), &KIMI_CODE), vec![]);
}

#[test]
fn kimi_s_compaction_ends_the_tally() {
    let compaction = COMPACTED
        .lines()
        .find(|l| l.contains("\"type\":\"context.apply_compaction\""))
        .unwrap();
    let last = RECORD
        .lines()
        .rfind(|l| l.contains("LedgerProbe done"))
        .unwrap();
    let compacted = format!("{}{compaction}\n{last}\n", until("call_g6"));
    assert_eq!(candidates(&compacted, &KIMI_CODE), vec![]);
}

#[test]
fn claude_code_s_form_finds_no_words_of_the_agent_in_kimi_s_record() {
    assert_eq!(candidates(RECORD, &CLAUDE_CODE), vec![]);
}

struct Stand {
    sandbox: Sandbox,
    council: Council,
    checkout: PathBuf,
    root: PathBuf,
    record: PathBuf,
}

/// Council renders `src/a.py`'s knowledge as `RENDER` characters `§`, answers `TERM` with an entry,
/// and has an empty rulebook.
fn council() -> (Council, String) {
    let context: String = std::iter::repeat_n('§', RENDER).collect();
    let context = json!({"text": context, "convention_keys": [], "knowledge_shown": [],
                         "receipt": "", "report": null})
    .to_string();
    let similar = json!({"results": [{"title": "Ledger probe", "fqn":
        format!("{PROJECT}::{FQN}")}]})
    .to_string();
    let route = format!("GET /api/v1/projects/{PROJECT}/knowledge-similar");
    let rules = json!({"text": "", "versions": [], "person_has_limits": false}).to_string();
    Council::serve(&[
        ("POST /mcp/hooks/file-context", &context),
        (&route, &similar),
        ("POST /mcp/hooks/project-rules", &rules),
    ])
}

/// A checkout known to Council as `PROJECT`, `council()`, and Kimi's record of `SESSION` where Kimi
/// keeps it.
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
    fs::create_dir_all(checkout.join("src")).unwrap();
    fs::write(checkout.join("src/a.py"), "x = 1\n").unwrap();
    let cache = council_hooks::project::resolution_file(&root, &checkout, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(&cache, PROJECT).unwrap();
    let record = PathBuf::from(sandbox.var("HOME"))
        .join(".kimi-code/sessions/wd_proj_0123456789ab")
        .join(SESSION)
        .join("agents/main");
    fs::create_dir_all(&record).unwrap();
    let record = record.join("wire.jsonl");
    Stand {
        sandbox,
        council,
        checkout,
        root,
        record,
    }
}

impl Stand {
    /// `hook`'s answer to Kimi's recorded `fixture` with `input`, the record standing as `text`.
    fn run(&self, hook: &str, fixture: &str, input: &Value, text: &str) -> String {
        fs::write(&self.record, text).unwrap();
        let mut payload: Value = serde_json::from_str(fixture).unwrap();
        payload["session_id"] = json!(SESSION);
        payload["cwd"] = json!(self.checkout.display().to_string());
        payload["tool_input"] = input.clone();
        let output = self
            .sandbox
            .hook(&["--agent", "kimi-code", hook], &payload.to_string());
        assert_eq!(output.status.code(), Some(0), "{output:?}");
        stdout(&output)
    }

    fn shell(&self, hook: &str, command: &str) -> String {
        self.run(hook, BEFORE_BASH, &json!({"command": command}), RECORD)
    }

    /// Kimi's `Read` names the file as the model gave it, relative to the session's directory.
    fn read_a(&self) -> String {
        self.run("context", BEFORE_READ, &json!({"path": "src/a.py"}), RECORD)
    }

    fn queued(&self) -> Vec<(String, String)> {
        let queue = self.root.join(SESSION).join("pending-delivery");
        let mut items: Vec<(String, String)> = fs::read_dir(&queue)
            .map(|d| d.flatten().map(|e| e.path()).collect::<Vec<_>>())
            .unwrap_or_default()
            .into_iter()
            .filter(|p| p.is_file() && !name(p).starts_with('.'))
            .map(|p| (name(&p), fs::read_to_string(&p).unwrap()))
            .collect();
        items.sort();
        items
    }

    fn log(&self) -> String {
        fs::read_to_string(self.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default()
    }
}

fn name(path: &Path) -> String {
    path.file_name().unwrap().to_string_lossy().into_owned()
}

/// The reason of a refusal, or a failure naming what came instead.
fn refusal(answer: &str) -> String {
    let out: Value = serde_json::from_str(answer.trim()).unwrap_or(Value::Null);
    let decision = &out["hookSpecificOutput"];
    assert_eq!(decision["permissionDecision"], "deny", "{answer}");
    decision["permissionDecisionReason"]
        .as_str()
        .unwrap_or("")
        .to_owned()
}

fn budgets(council: &Council) -> Vec<u64> {
    council
        .asked()
        .into_iter()
        .filter(|a| a.line.starts_with("POST /mcp/hooks/file-context"))
        .map(|a| {
            serde_json::from_str::<Value>(&a.body).unwrap()["budget_chars"]
                .as_u64()
                .unwrap_or(0)
        })
        .collect()
}

#[test]
fn a_file_s_context_kimi_would_lose_beside_the_call_is_queued_whole() {
    let stand = stand();
    let said = stand.read_a();
    assert_eq!(
        budgets(&stand.council),
        [WIDE],
        "asked once, for the refusal's channel\n{}",
        stand.log()
    );
    assert!(
        !said.contains("§§§§"),
        "beside the call, where Kimi's model never reads it: {said:.300}"
    );
    let queued = stand.queued();
    assert_eq!(queued.len(), 1, "{queued:?}\n{}", stand.log());
    assert!(queued[0].0.starts_with("context-"), "{queued:?}");
    assert_eq!(
        queued[0].1.chars().filter(|c| *c == '§').count(),
        RENDER,
        "queued whole"
    );
}

#[test]
fn the_next_call_hands_the_queued_context_over_as_its_refusal() {
    let stand = stand();
    stand.read_a();
    let reason = refusal(&stand.shell("deliver-to-agent", "ls"));
    assert_eq!(
        reason.chars().filter(|c| *c == '§').count(),
        RENDER,
        "the whole render rides the refusal"
    );
    assert!(reason.contains(HANDOVER), "{reason:.300}");
    assert!(stand.queued().is_empty(), "{:?}", stand.queued());
}

fn says_the_recollection(text: &str) -> bool {
    text.contains(&format!("[Recall] You have used \"{TERM}\" 5 times"))
        && text.contains(&format!("get_knowledge(\"{FQN}\")"))
}

#[test]
fn kimi_s_recollection_is_queued_not_said_beside_a_call_that_carries_nothing() {
    let stand = stand();
    let answer = stand.shell("recall-trigger", "echo one");
    assert!(
        !says_the_recollection(&answer),
        "said beside the call: {answer}"
    );
    let queued = stand.queued();
    assert_eq!(queued.len(), 1, "{queued:?}\n{}", stand.log());
    assert!(says_the_recollection(&queued[0].1), "{queued:?}");
    let asked = format!("GET /api/v1/projects/{PROJECT}/knowledge-similar");
    assert!(
        stand.council.wait_for(&asked).is_some(),
        "the base was asked"
    );
}

#[test]
fn the_next_call_hands_kimi_s_queued_recollection_over_as_its_refusal() {
    let stand = stand();
    stand.shell("recall-trigger", "echo one");
    let reason = refusal(&stand.shell("deliver-to-agent", "echo two"));
    assert!(
        says_the_recollection(&reason) && reason.contains(HANDOVER),
        "{reason}"
    );
    assert!(stand.queued().is_empty(), "{:?}", stand.queued());
}

/// What the reader's window holds as read whole, after `knowledge-read` on Kimi's call of `tool` —
/// Kimi hands the call's answer as `tool_output`, a string.
fn held_after_reading_through(tool: &str) -> (String, Stand) {
    let stand = stand();
    let mut payload: Value = serde_json::from_str(AFTER_MCP).unwrap();
    payload["tool_name"] = json!(tool);
    payload["tool_output"] = json!(ANSWER);
    let input = json!({"fqn": "knowledge/note/x"});
    let said = stand.run("knowledge-read", &payload.to_string(), &input, RECORD);
    assert!(said.is_empty(), "{said}");
    let path = stand.record.display().to_string();
    let own = window::Transcript {
        path: &path,
        mark: Some(KIMI_CODE.compaction),
    };
    let window = window::window_dir(&stand.root, SESSION, "", own).unwrap();
    let whole = fs::read_to_string(window.join("knowledge-whole")).unwrap_or_default();
    (whole, stand)
}

/// `knowledge-read` on Kimi's name for Council's tool: what the read handed over whole is held in the
/// reader's window; another server's tool is no read.
#[test]
fn a_whole_read_through_kimi_s_name_for_the_tool_is_held_in_the_reader_s_window() {
    let key = delivery_key::delivery_key("p::knowledge/note/x", "h1");
    for (tool, held) in [
        ("mcp__ai-council__get_knowledge", true),
        ("mcp__other__get_knowledge", false),
    ] {
        let (whole, stand) = held_after_reading_through(tool);
        let found = whole.split_whitespace().any(|f| f == key);
        assert_eq!(found, held, "{tool}: {whole:?}\n{}", stand.log());
    }
}

/// What a person reads about Kimi: the project's rules work there; a file's knowledge works but for an
/// entry a long read hands over past the 2 000 characters Kimi shows a hook; the KB-first gate works but
/// for the person's waiver of it for one conversation.
#[test]
fn kimi_s_knowledge_functions_work() {
    let lacks: Vec<(String, _, String)> = adapters::lacks("kimi-code")
        .iter()
        .map(|(hook, gap, why)| ((*hook).to_owned(), *gap, (*why).to_owned()))
        .collect();
    let functions = standing(&lacks, true);
    let state = |function: Function| functions.iter().find(|it| it.function == function).unwrap();
    let rules = state(Function::Rules);
    assert_eq!(rules.state, State::Works, "{rules:?}");
    for (function, word) in [
        (Function::FileKnowledge, "2 000"),
        (Function::KnowledgeFirst, "waive"),
    ] {
        let it = state(function);
        assert_eq!(it.state, State::Partly, "{it:?}");
        assert!(it.why.len() == 1 && it.why[0].contains(word), "{it:?}");
    }
}
