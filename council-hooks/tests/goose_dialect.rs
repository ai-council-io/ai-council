//! Goose's dialect, on payloads Goose 1.61.1 itself handed a recording hook (HK-7.35 part 6,
//! 2026-12-02): the public build in a sandbox HOME on a fake OpenAI-compatible model, `goose run`
//! for one turn that called `shell`, `write`, `edit`, `tree` and a failing `shell`, and `goose
//! session` for the start of a session in a window. The sandbox's directory in them is replaced by
//! `/work`; nothing else was written by hand.
//!
//! Every expectation here is a fact of the recording, of the measurement beside it or of Goose's own
//! source at that tag: Goose's own field names (`event`, `working_dir`, `message`, `tool_call_id`), no
//! tool answer after a call, a `SessionStart` in a window without `working_dir` and one before a
//! prompt with it, and a hook's text reaching the model only as a refusal before a call or a hold of
//! the turn's end, the person only as a banner in a window.

mod support;

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};
use support::Sandbox;

const GOOSE: &str = "goose";
const MACHINE_ID: &str = "5b7095eb-1c2d-4e5f-8a9b-0c1d2e3f4a5b";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(GOOSE)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(GOOSE).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> Option<String> {
    let (_, dialect) = adapters::for_agent(GOOSE).unwrap();
    dialect.render(event_name, reply)
}

fn json(out: &str) -> serde_json::Value {
    serde_json::from_str(out.trim()).unwrap_or_else(|error| panic!("{out:?}: {error}"))
}

#[test]
fn every_recorded_event_is_read_at_its_moment() {
    for (name, moment) in [
        ("session-start-before-a-prompt", Moment::SessionStart),
        ("session-start-in-a-window", Moment::SessionStart),
        ("prompt", Moment::Prompt),
        ("before-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("after-failed-shell", Moment::Other),
        ("pre-tool-use-result", Moment::Other),
        ("stop", Moment::TurnEnd),
        ("session-end", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// Goose reads a session start's output only in a window (`goose session`, banners), and fires the
/// start before a saved prompt (`goose run`) without reading it — the two differ by `working_dir`.
#[test]
fn a_start_in_a_window_is_told_from_a_start_before_a_prompt() {
    assert_eq!(event("session-start-in-a-window").name, "SessionStart");
    assert_eq!(
        event("session-start-before-a-prompt").name,
        "SessionStart:prompt"
    );
}

#[test]
fn the_session_the_prompt_and_the_call_are_read() {
    let prompt = event("prompt");
    assert_eq!(prompt.session_id, "20261202_1");
    assert_eq!(prompt.cwd, "/work");
    assert_eq!(prompt.prompt.as_deref(), Some("probe prompt"));
    assert_eq!(prompt.turn_id, "");
    assert_eq!(event("before-shell").reader.call_id, "call_0");
}

/// A session start in a window and the session's end carry no `working_dir`; Goose runs the hook in
/// its own directory, which is the session's.
#[test]
fn without_a_working_dir_the_hook_s_own_directory_is_the_session_s() {
    let here = std::env::current_dir().unwrap().display().to_string();
    assert_eq!(event("session-start-in-a-window").cwd, here);
    assert_eq!(event("session-end").cwd, here);
}

#[test]
fn each_tool_goose_called_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-shell"),
        ToolKind::Shell {
            command: "echo smoke > a.txt && cat a.txt".to_owned()
        }
    );
    let written = ToolKind::Writes {
        paths: vec!["/work/b.txt".to_owned()],
    };
    assert_eq!(
        kind("before-write"),
        written,
        "a relative path is read from the session's directory"
    );
    assert_eq!(kind("after-edit"), written);
    assert_eq!(kind("before-tree"), ToolKind::Other);
}

/// Measured and in the source: Goose hands a hook no answer of the call it ran.
#[test]
fn a_finished_call_carries_no_answer() {
    assert_eq!(event("after-write").tool.unwrap().result, "");
}

#[test]
fn a_refusal_reaches_the_model_before_a_call() {
    let reply = Reply {
        refusal: Some("ASK FIRST".to_owned()),
        ..Reply::default()
    };
    let out = json(&rendered("PreToolUse", &reply).expect("a refusal is carried"));
    assert_eq!(out["decision"], "block");
    assert_eq!(out["reason"], "ASK FIRST");
    assert_eq!(
        rendered("PreToolUse", &Reply::default()).as_deref(),
        Some(""),
        "anything else on stdout is a failed hook to Goose"
    );
}

#[test]
fn a_held_turn_end_reaches_the_model() {
    let reply = Reply::hold("CHECKLIST");
    let out = json(&rendered("Stop", &reply).expect("a hold is carried"));
    assert_eq!(out["decision"], "block");
    assert_eq!(out["reason"], "CHECKLIST");
    assert_eq!(rendered("Stop", &Reply::default()).as_deref(), Some(""));
}

/// Measured: a banner printed on a session start in a window reaches the person; nothing printed
/// on a start before a prompt, a prompt, after a call or at the session's end reaches anyone.
#[test]
fn the_person_is_told_by_a_banner_in_a_window_and_only_there() {
    let said = Reply::said_only("Council needs attention");
    let out = json(&rendered("SessionStart", &said).expect("a window shows banners"));
    assert_eq!(out["banner"], "Council needs attention");
    let text = Reply::text("NOTICE");
    assert_eq!(
        json(&rendered("SessionStart", &text).unwrap())["banner"],
        "NOTICE"
    );
    for name in [
        "SessionStart:prompt",
        "UserPromptSubmit",
        "PostToolUse",
        "SessionEnd",
    ] {
        assert_eq!(rendered(name, &text), None, "{name}");
        assert_eq!(rendered(name, &said), None, "{name}");
    }
}

/// Goose numbers sessions by day in each person's own database (`20261202_1` in every sandbox HOME
/// measured), and Council keys a session by its id everywhere — the hooks' state on the machine and
/// the server's session rows. A hook run for Goose keys it by the id with the install's own mark.
#[test]
fn a_goose_session_is_keyed_by_its_id_and_the_install_s_mark() {
    let sandbox = Sandbox::new();
    let hooks_root = Path::new(&sandbox.var("HOME")).join(".claude/hooks");
    fs::create_dir_all(&hooks_root).unwrap();
    fs::write(
        hooks_root.join(".ai-council-machine-id"),
        format!("{MACHINE_ID}\n"),
    )
    .unwrap();
    let state = Path::new(&sandbox.var("AI_COUNCIL_STATE_ROOT")).to_path_buf();
    let ours = state.join("goose-5b7095eb1c2d-20261202_1");
    let bare = state.join("20261202_1");
    for dir in [&ours, &bare] {
        fs::create_dir_all(dir).unwrap();
        fs::write(dir.join("doc-reminder"), "").unwrap();
    }
    let out = sandbox.hook(
        &["--agent", GOOSE, "cleanup-dedup"],
        &payload("session-end"),
    );
    assert_eq!(out.status.code(), Some(0), "{out:?}");
    assert!(!ours.exists(), "the ended session's state is gone");
    assert!(
        bare.is_dir(),
        "another install's session of the same number is not this one"
    );
}

#[test]
fn what_goose_cannot_carry_is_said() {
    let lacks: Vec<&str> = adapters::lacks(GOOSE).iter().map(|lack| lack.0).collect();
    for hook in [
        "project-conventions",
        "context",
        "kb-gate",
        "deliver-to-agent",
        "knowledge-tree",
        "knowledge-provenance",
    ] {
        assert!(lacks.contains(&hook), "{hook} not named: {lacks:?}");
    }
}
