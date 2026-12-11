//! The hand-over in Factory Droid (`deliver-to-agent`), on the session record Droid 1.25.0 wrote itself
//! on a fake model against the local stand, the tree's program installed for it
//! (`tests/transcripts/factory-droid/handed-over.jsonl`, 2026-12-09, HK-7.38 part 2a; sandbox paths made
//! neutral, long texts cut in their middle). The model ran `head -3 scripts/internal/factory_leg.py`
//! three times and `head -2 …` once: the first call was refused with the project's rulebook (and the
//! gate), the second with the file's queued knowledge, the third and fourth ran.
//!
//! Droid's payload names no call: its id is read from the record, the last `tool_use` of the payload's
//! tool with the payload's input. A hand-over is a debt until the record shows the refusal reached the
//! model — a `tool_result` with `is_error` carrying the hand-over's sentence.

mod support;

use std::fs;
use std::path::PathBuf;

use council_hooks::adapters;
use council_hooks::functions::{standing, Function, State};
use serde_json::{json, Value};
use support::council::Council;
use support::{stdout, Sandbox};

const RECORD: &str = include_str!("transcripts/factory-droid/handed-over.jsonl");
const BEFORE_EXECUTE: &str = include_str!("payloads/factory-droid/before-execute.json");
const SESSION: &str = "s-droid-hand-over";
const PROJECT: &str = "p-1";
/// The sentence a hand-over is recognised by (`drain::PHRASE`).
const HANDOVER: &str = "was not run yet — this session is receiving";
const RULE: &str = "[MUST] Rule A, whole. (convention/a)";
const HEAD_3: &str = "head -3 scripts/internal/factory_leg.py";
const HEAD_2: &str = "head -2 scripts/internal/factory_leg.py";
/// Droid's ids of the four calls, in the record's order.
const FIRST: &str = "call_402b0ffc5bad13a0_0";
const THIRD: &str = "call_b9435ad31bb4f3df_0";

struct Stand {
    sandbox: Sandbox,
    _council: Council,
    checkout: PathBuf,
    root: PathBuf,
    record: PathBuf,
}

/// A checkout known to Council as `PROJECT`, and a Council that serves its rulebook.
fn stand() -> Stand {
    let rules =
        json!({"text": format!("Project rules:\n  {RULE}"), "versions": [["convention/a", 3]],
                       "person_has_limits": true})
        .to_string();
    let (council, url) = Council::serve(&[("POST /mcp/hooks/project-rules", &rules)]);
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
    let checkout = known_checkout(&sandbox, &root);
    let record = sandbox
        .path()
        .join(".factory/sessions/-work-cwd")
        .join(format!("{SESSION}.jsonl"));
    fs::create_dir_all(record.parent().unwrap()).unwrap();
    Stand {
        sandbox,
        _council: council,
        checkout,
        root,
        record,
    }
}

/// The checkout the record's calls read, resolved to `PROJECT` from the cache the hooks keep.
fn known_checkout(sandbox: &Sandbox, root: &std::path::Path) -> PathBuf {
    let checkout = sandbox.path().join("proj");
    fs::create_dir_all(checkout.join("scripts/internal")).unwrap();
    fs::write(checkout.join("scripts/internal/factory_leg.py"), "leg\n").unwrap();
    let cache = council_hooks::project::resolution_file(root, &checkout, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(&cache, PROJECT).unwrap();
    checkout
}

/// The record's lines through the `tool_use` of `call` — as a hook of that call finds it: Droid writes
/// the call before its hooks run.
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

impl Stand {
    /// The hand-over's answer to Droid's shell call `command`, the record standing through `call`.
    fn hand_over(&self, call: &str, command: &str) -> String {
        fs::write(&self.record, through(call)).unwrap();
        let mut payload: Value = serde_json::from_str(BEFORE_EXECUTE).unwrap();
        payload["session_id"] = json!(SESSION);
        payload["cwd"] = json!(self.checkout.display().to_string());
        payload["transcript_path"] = json!(self.record.display().to_string());
        let summary = if command == HEAD_3 {
            "peek"
        } else {
            "peek less"
        };
        payload["tool_input"] = json!({"command": command, "riskLevel": "low", "summary": summary});
        let output = self.sandbox.hook(
            &["--agent", "factory-droid", "deliver-to-agent"],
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

    fn log(&self) -> String {
        fs::read_to_string(self.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default()
    }
}

/// Droid's refusal: Claude Code's envelope with `permissionDecision: deny`.
fn refusal(answer: &str) -> String {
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

#[test]
fn the_record_s_lines_are_what_these_tests_read() {
    let refused = RECORD
        .lines()
        .find(|l| l.contains(&format!("\"tool_use_id\":\"{FIRST}\"")))
        .unwrap();
    assert!(refused.contains("\"is_error\":true") && refused.contains(HANDOVER));
    let ran = RECORD
        .lines()
        .find(|l| l.contains(&format!("\"tool_use_id\":\"{THIRD}\"")))
        .unwrap();
    assert!(ran.contains("\"is_error\":false") && !ran.contains(HANDOVER));
}

#[test]
fn a_hand_over_the_record_shows_refused_is_settled_and_the_rulebook_is_held() {
    let stand = stand();
    let first = refusal(&stand.hand_over(FIRST, HEAD_3));
    assert!(first.contains(RULE) && first.contains(HANDOVER), "{first}");
    assert!(
        stand.debt(FIRST).is_dir(),
        "owed until the record shows it\n{}",
        stand.log()
    );
    let next = stand.hand_over("call_48d236f1d61b9638_0", HEAD_3);
    assert!(next.trim().is_empty(), "nothing more to hand over: {next}");
    assert!(
        !stand.debt(FIRST).exists(),
        "the record shows the refusal reached the model\n{}",
        stand.log()
    );
    assert!(stand.rulebook_in_window());
}

#[test]
fn a_hand_over_on_a_call_droid_ran_is_handed_over_again() {
    let stand = stand();
    let first = refusal(&stand.hand_over(THIRD, HEAD_3));
    assert!(first.contains(RULE), "{first}");
    assert!(stand.debt(THIRD).is_dir(), "{}", stand.log());
    let again = refusal(&stand.hand_over("call_4a830276657b4660_0", HEAD_2));
    assert!(
        again.contains(RULE),
        "the call ran, so the model never got it: {again}"
    );
    assert!(!stand.rulebook_in_window());
}

/// What a person reads about Droid: the rulebook handed over by refusal makes its project rules work
/// whole (its knowledge about files — `recall_factory`).
#[test]
fn droid_s_project_rules_work() {
    let lacks: Vec<(String, _, String)> = adapters::lacks("factory-droid")
        .iter()
        .map(|(hook, gap, why)| ((*hook).to_owned(), *gap, (*why).to_owned()))
        .collect();
    let rules = standing(&lacks, true)
        .into_iter()
        .find(|it| it.function == Function::Rules)
        .unwrap();
    assert_eq!(rules.state, State::Works, "{rules:?}");
}
