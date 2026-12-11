//! Hermes Agent's dialect, on payloads Hermes 0.23.3 itself handed a recording shell hook (HK-6.4,
//! 2026-11-22): the tagged release installed by its own lock in a sandbox HOME, on a fake OpenAI
//! chat model, one turn that called `terminal`, `write_file`, `patch` and `read_file`. Machine paths
//! in them are replaced by `/work`, `/home` and `/opt/hermes-agent`; nothing else was written by hand.
//!
//! Every expectation here is a fact of the recording: the event is `hook_event_name` in Hermes's own
//! names, the turn is `extra.turn_id`, `on_session_end` comes after every turn while the session
//! closes with `on_session_finalize`, and the payload's `cwd` is Hermes's own directory, not the
//! session's — so a relative path stays relative.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const HERMES: &str = "hermes";
const SESSION: &str = "local-e6447d91bbcdd4b898ec6b3ea002ac417a6d4afae0cc9a3f31943eae7fe7f158";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(HERMES)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(HERMES).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

#[test]
fn every_recorded_event_is_read_at_its_moment() {
    for (name, moment) in [
        ("session-start", Moment::SessionStart),
        ("prompt", Moment::Prompt),
        ("before-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("verify", Moment::TurnEnd),
        ("session-finalize", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// `on_session_end` fires after every turn; the session itself ends with `on_session_finalize`.
#[test]
fn the_event_hermes_sends_after_every_turn_is_not_the_end_of_the_session() {
    let after_a_turn = event("turn-end");
    assert_ne!(after_a_turn.moment, Moment::SessionEnd);
    assert_eq!(after_a_turn.name, "on_session_end");
}

#[test]
fn the_session_and_the_turn_are_read_from_hermes_s_own_fields() {
    let prompt = event("prompt");
    assert_eq!(prompt.session_id, SESSION);
    assert_eq!(prompt.turn_id, format!("{SESSION}:{SESSION}:408e5b07"));
    assert_eq!(event("before-shell").turn_id, prompt.turn_id);
}

/// The payload's `cwd` is where Hermes runs from (its install directory), not the session's
/// directory, so a relative path is not made absolute against it.
#[test]
fn each_tool_hermes_called_is_read_for_what_it_does_and_a_relative_path_stays_relative() {
    assert_eq!(
        kind("before-shell"),
        ToolKind::Shell {
            command: "echo probe > probe.txt".to_owned()
        }
    );
    let notes = ToolKind::Writes {
        paths: vec!["notes.md".to_owned()],
    };
    assert_eq!(kind("before-write-file"), notes);
    assert_eq!(kind("before-patch"), notes);
    assert_eq!(
        kind("before-read-file"),
        ToolKind::Reads {
            path: "probe.txt".to_owned()
        }
    );
    assert_eq!(
        event("before-read-file").payload["cwd"],
        "/opt/hermes-agent"
    );
}

/// Measured on 0.23.3: only `pre_llm_call`'s `context` reaches the model as text; what a hook
/// prints on a tool event or at the session's start does not.
#[test]
fn only_the_prompt_event_carries_text_to_the_model() {
    let (_, dialect) = adapters::for_agent(HERMES).unwrap();
    let reply = Reply::text("replaced: x.sh".to_owned());
    let out = dialect
        .render("pre_llm_call", &reply)
        .expect("pre_llm_call");
    let answer: serde_json::Value = serde_json::from_str(&out).unwrap();
    assert_eq!(answer, serde_json::json!({"context": "replaced: x.sh"}));
    for name in [
        "on_session_start",
        "pre_tool_call",
        "post_tool_call",
        "pre_verify",
        "on_session_end",
        "on_session_finalize",
    ] {
        assert_eq!(dialect.render(name, &reply), None, "{name}");
    }
}

#[test]
fn a_payload_that_is_not_hermes_s_is_still_read_without_a_panic() {
    let (_, dialect) = adapters::for_agent(HERMES).unwrap();
    assert!(matches!(dialect.read(""), Inbound::Empty));
    match dialect.read("not json") {
        Inbound::Event(event) => assert_eq!(event.moment, Moment::Other),
        other => panic!("{other:?}"),
    }
}
