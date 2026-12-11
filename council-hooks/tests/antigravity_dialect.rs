//! The `antigravity` dialect, on payloads Antigravity CLI 1.5.14 itself handed a recording hook from
//! `~/.gemini/config/hooks.json` (HK-6.9, 2026-11-23): the release build in a sandbox HOME, on a fake
//! Gemini API (`GEMINI_API_KEY` and `GOOGLE_GEMINI_BASE_URL`), one turn that called `run_command`,
//! `write_file`, `edit_file` and `read_file`. The session's directory in them is replaced by `/work`
//! and the home by `/home`; nothing else was written by hand.
//!
//! Every expectation is a fact of the recording: the event is `hookEventName`, the session
//! `conversationId`, `PreInvocation` runs before every model call (`invocationNum` from 0), the tool is
//! `toolCall.name` with `toolCall.args`, its paths absolute, and `Stop` ends the turn.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const ANTIGRAVITY: &str = "antigravity";
const SESSION: &str = "0a830a3c-6c31-4d46-91bd-be93def727cd";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(ANTIGRAVITY)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(ANTIGRAVITY).unwrap();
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
        ("continuation", Moment::Continuation),
        ("before-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("after-invocation", Moment::Other),
        ("turn-end", Moment::TurnEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

#[test]
fn the_session_is_the_conversation() {
    assert_eq!(event("prompt").session_id, SESSION);
    assert_eq!(event("before-read").session_id, SESSION);
}

#[test]
fn each_tool_antigravity_called_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-shell"),
        ToolKind::Shell {
            command: "echo probe > probe.txt".to_owned()
        }
    );
    let notes = ToolKind::Writes {
        paths: vec!["/work/notes.md".to_owned()],
    };
    assert_eq!(kind("before-write"), notes);
    assert_eq!(kind("before-edit"), notes);
    assert_eq!(
        kind("before-read"),
        ToolKind::Reads {
            path: "/work/probe.txt".to_owned()
        }
    );
}

/// Measured on 1.5.14: a `systemMessage` step injected from `PreInvocation` or `SessionStart`
/// reaches the model and stays in the conversation; a tool event's answer carries no text.
#[test]
fn the_model_call_and_the_session_start_carry_text_to_the_model() {
    let (_, dialect) = adapters::for_agent(ANTIGRAVITY).unwrap();
    let reply = Reply::text("replaced: x.sh".to_owned());
    for name in ["PreInvocation", "SessionStart"] {
        let out = dialect.render(name, &reply).expect(name);
        let answer: serde_json::Value = serde_json::from_str(&out).unwrap();
        assert_eq!(
            answer,
            serde_json::json!({"injectSteps": [{"systemMessage": {"systemMessage": "replaced: x.sh"}}]}),
            "{name}"
        );
    }
    for name in ["PreToolUse", "PostToolUse", "PostInvocation", "Stop"] {
        assert_eq!(dialect.render(name, &reply), None, "{name}");
    }
}

#[test]
fn a_payload_that_is_not_antigravity_s_is_still_read_without_a_panic() {
    let (_, dialect) = adapters::for_agent(ANTIGRAVITY).unwrap();
    assert!(matches!(dialect.read(""), Inbound::Empty));
    match dialect.read("not json") {
        Inbound::Event(event) => assert_eq!(event.moment, Moment::Other),
        other => panic!("{other:?}"),
    }
}
