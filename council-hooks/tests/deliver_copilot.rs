//! The hand-over in GitHub Copilot CLI (`deliver-to-agent`), on the session record Copilot 1.0.118 wrote
//! itself on a fake model with the hook registered first on its PreToolUse
//! (`tests/transcripts/copilot-cli/events-handed-over.jsonl`, 2026-12-04, HK-7.37 part 2b) and its
//! recorded payload. In the record `call_0` is a shell call the hook refused with the project's
//! rulebook, `call_0r` the same call sent again, `call_2` a shell call that ran, `call_3` a file read
//! whose start is the record's last line.
//!
//! Copilot names its record only on Stop, so the program finds it by the session's id and waits until
//! it holds the start of the hook's own call. The RULEBOOK now rides beside the call as
//! `additionalContext` and blocks nothing (`knowledge/note/2e07764e…`); a queued item still rides in
//! a refusal, a debt until that record shows the refusal reached the model.

mod support;

use std::fs;
use std::path::PathBuf;

use council_hooks::adapters;
use council_hooks::functions::{standing, Function, State};
use serde_json::{json, Value};
use support::council::Council;
use support::{stdout, Sandbox};

const RECORD: &str = include_str!("transcripts/copilot-cli/events-handed-over.jsonl");
const BEFORE_BASH: &str = include_str!("payloads/copilot-cli/before-bash.json");
const SESSION: &str = "a023ed13-72a7-4bcd-98e9-b67be65938d6";
const PROJECT: &str = "p-1";
const RULE: &str = "[MUST] Rule A, whole. (convention/a)";

struct Stand {
    sandbox: Sandbox,
    _council: Council,
    checkout: PathBuf,
    root: PathBuf,
}

fn rules_answer() -> String {
    json!({"text": format!("Project rules:\n  {RULE}"), "versions": [["convention/a", 3]],
           "person_has_limits": true})
    .to_string()
}

/// A checkout known to Council as `PROJECT`, and a Council that serves its rulebook.
fn stand() -> Stand {
    let (council, url) = Council::serve(&[("POST /mcp/hooks/project-rules", &rules_answer())]);
    let mut sandbox = Sandbox::new();
    let checkout = sandbox.path().join("proj");
    fs::create_dir_all(checkout.join("scripts/internal")).unwrap();
    fs::write(
        checkout.join("scripts/internal/x.py"),
        "class Entry: pass\n",
    )
    .unwrap();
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
        _council: council,
        checkout,
        root,
    }
}

impl Stand {
    /// Copilot's record of the session, standing as its first `lines` lines (`WHOLE`: all of them).
    fn record(&self, lines: usize) {
        let path = PathBuf::from(self.sandbox.var("HOME"))
            .join(".copilot/session-state")
            .join(SESSION)
            .join("events.jsonl");
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        let kept: Vec<&str> = RECORD.lines().take(lines).collect();
        fs::write(path, format!("{}\n", kept.join("\n"))).unwrap();
    }

    /// An item another hook queued for this reader, waiting for the next hand-over.
    fn queue_item(&self, name: &str, text: &str) {
        let queue = self.root.join(SESSION).join("pending-delivery");
        fs::create_dir_all(&queue).unwrap();
        fs::write(queue.join(name), text).unwrap();
    }

    /// The hook's answer to Copilot's recorded shell call, made as `call`.
    fn hand_over(&self, call: &str) -> String {
        let mut payload: Value = serde_json::from_str(BEFORE_BASH).unwrap();
        payload["session_id"] = json!(SESSION);
        payload["cwd"] = json!(self.checkout.display().to_string());
        payload["tool_use_id"] = json!(call);
        payload["tool_input"] = json!({"command": "grep -rn Entry scripts/internal"});
        let output = self.sandbox.hook(
            &["--agent", "copilot-cli", "deliver-to-agent"],
            &payload.to_string(),
        );
        assert_eq!(output.status.code(), Some(0), "{output:?}");
        stdout(&output)
    }

    fn debt(&self, call: &str) -> PathBuf {
        self.root.join(SESSION).join("owed-delivery").join(call)
    }

    fn rulebook_in_window(&self) -> bool {
        self.root
            .join(SESSION)
            .join("window-0")
            .join(format!("rulebook-{PROJECT}"))
            .is_file()
    }
}

/// How much of `RECORD` stood when Copilot ran a hook: through `call_0`'s start (line 14), through
/// that call's hook but not its refusal (16), through `call_2`'s start (40), all of it.
const AT_CALL_0: usize = 14;
const REFUSAL_UNWRITTEN: usize = 16;
const AT_CALL_2: usize = 40;
const WHOLE: usize = usize::MAX;

/// The answer as Copilot reads it: its top-level fields.
fn parsed(answer: &str) -> Value {
    serde_json::from_str(answer.trim()).unwrap_or(Value::Null)
}

/// Copilot's refusal reason, from a top-level `permissionDecision: deny`.
fn refusal(answer: &str) -> String {
    let out = parsed(answer);
    assert_eq!(out["permissionDecision"], "deny", "not a refusal: {answer}");
    out["permissionDecisionReason"].as_str().unwrap().to_owned()
}

/// The text a call carried BESIDE it (top-level `additionalContext`).
fn context_of(answer: &str) -> String {
    parsed(answer)["additionalContext"]
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

#[test]
fn the_record_s_lines_are_where_these_tests_cut_it() {
    let lines: Vec<&str> = RECORD.lines().collect();
    let starts = |line: &str, call: &str| {
        line.contains("\"type\":\"tool.execution_start\"")
            && line.contains(&format!("\"toolCallId\":\"{call}\""))
    };
    assert!(starts(lines[AT_CALL_0 - 1], "call_0"));
    assert!(lines[REFUSAL_UNWRITTEN - 1].contains("\"type\":\"hook.end\""));
    assert!(lines[REFUSAL_UNWRITTEN].contains("\"type\":\"tool.execution_complete\""));
    assert!(starts(lines[AT_CALL_2 - 1], "call_2"));
    assert!(starts(lines.last().unwrap(), "call_3"));
}

#[test]
fn the_rulebook_reaches_copilot_beside_the_window_s_first_call() {
    let stand = stand();
    stand.record(AT_CALL_0);
    let first = stand.hand_over("call_0");
    let out = parsed(&first);
    assert!(
        out["permissionDecision"].is_null(),
        "a page blocks no call: {first}"
    );
    let context = context_of(&first);
    assert!(
        context.starts_with("Project rulebook: part 1 of 1"),
        "{context}"
    );
    assert!(context.contains(RULE), "the rulebook whole: {context}");
    assert!(
        !stand.debt("call_0").exists(),
        "a page is not a refusal: nothing is owed"
    );
    assert!(
        stand.rulebook_in_window(),
        "the window holds the rulebook once it was handed over"
    );
}

#[test]
fn the_window_s_rulebook_comes_once_and_not_again() {
    let stand = stand();
    stand.record(AT_CALL_0);
    assert!(!context_of(&stand.hand_over("call_0")).is_empty());
    assert_eq!(stand.hand_over("call_0r"), "", "nothing more to hand over");
    assert!(stand.rulebook_in_window());
    assert_eq!(stand.hand_over("call_3"), "", "and not handed over again");
}

#[test]
fn a_queued_item_copilot_has_not_recorded_yet_holds_the_next_call() {
    let stand = stand();
    stand.record(AT_CALL_0);
    stand.queue_item("ctx-1", "Rules for scripts/internal/x.py\n");
    let first = stand.hand_over("call_0");
    assert!(
        refusal(&first).contains("deferred item"),
        "the queued item is refused: {first}"
    );
    assert!(
        context_of(&first).contains(RULE),
        "the page still rides beside it: {first}"
    );
    stand.record(REFUSAL_UNWRITTEN);
    assert_eq!(
        stand.hand_over("call_0r"),
        "",
        "no verdict yet: nothing new on this call"
    );
    assert!(stand.debt("call_0").is_dir(), "still owed");
}

#[test]
fn a_queued_item_whose_call_copilot_ran_is_handed_over_again() {
    let stand = stand();
    stand.record(AT_CALL_2);
    stand.queue_item("ctx-1", "Rules for scripts/internal/x.py\n");
    let first = stand.hand_over("call_2");
    assert!(refusal(&first).contains("deferred item"), "{first}");
    stand.record(WHOLE);
    let again = stand.hand_over("call_3");
    assert!(
        refusal(&again).contains("deferred item"),
        "the item nobody confirmed comes again: {again}"
    );
    assert!(!stand.debt("call_2").exists());
}

#[test]
fn copilot_s_record_confirms_the_queued_item_and_the_call_sent_again_goes_through() {
    let stand = stand();
    stand.record(AT_CALL_0);
    stand.queue_item("ctx-1", "Rules for scripts/internal/x.py\n");
    assert!(refusal(&stand.hand_over("call_0")).contains("deferred item"));
    stand.record(WHOLE);
    assert_eq!(stand.hand_over("call_0r"), "", "nothing more to hand over");
    assert!(!stand.debt("call_0").exists(), "the debt is settled");
    assert!(
        stand.rulebook_in_window(),
        "the page was booked when handed over"
    );
    assert_eq!(stand.hand_over("call_3"), "", "and not handed over again");
}

#[test]
fn copilot_s_project_rules_work_whole_once_the_rulebook_is_handed_over() {
    let lacks: Vec<(String, _, String)> = adapters::lacks("copilot-cli")
        .iter()
        .map(|(hook, gap, why)| ((*hook).to_owned(), *gap, (*why).to_owned()))
        .collect();
    let rules = standing(&lacks, true)
        .into_iter()
        .find(|it| it.function == Function::Rules)
        .unwrap();
    assert_eq!(rules.state, State::Works, "{rules:?}");
}
