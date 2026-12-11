//! The `gemini` dialect, on payloads Gemini CLI 0.70.0 itself handed a recording hook from the user's
//! `~/.gemini/settings.json` (HK-6.9, 2026-11-23): the npm release in a sandbox HOME, on a fake Gemini API
//! (`GEMINI_API_KEY` and `GOOGLE_GEMINI_BASE_URL`), one turn that called `run_shell_command`,
//! `write_file`, `replace` and `read_file`. The session's directory in them is replaced by `/work` and
//! the home by `/home`; nothing else was written by hand.
//!
//! Every expectation is a fact of the recording: the fields are Claude Code's (`session_id`, `cwd`,
//! `hook_event_name`, `tool_name`, `tool_input`) under Gemini's own event names, `cwd` is the
//! session's directory, so a relative path is made absolute against it.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const GEMINI: &str = "gemini-cli";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(GEMINI)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(GEMINI).unwrap();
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
        ("turn-end", Moment::TurnEnd),
        ("session-end", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

#[test]
fn the_session_is_gemini_s_own_id() {
    assert_eq!(
        event("prompt").session_id,
        "4fdf6ec8-2d7a-4e0d-b0cb-0d67543dfde9"
    );
    assert_eq!(
        event("before-read").session_id,
        "4fdf6ec8-2d7a-4e0d-b0cb-0d67543dfde9"
    );
}

#[test]
fn each_tool_gemini_called_is_read_for_what_it_does_and_its_path_from_the_session_s_directory() {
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

/// Measured on 0.70.0: `hookSpecificOutput.additionalContext` reaches the model from `SessionStart`,
/// `BeforeAgent` and `AfterTool`; the other events carry no text, and stdout must be JSON alone.
#[test]
fn the_events_measured_to_carry_text_answer_with_additional_context() {
    let (_, dialect) = adapters::for_agent(GEMINI).unwrap();
    let reply = Reply::text("replaced: x.sh".to_owned());
    for name in ["SessionStart", "BeforeAgent", "AfterTool"] {
        let out = dialect.render(name, &reply).expect(name);
        let answer: serde_json::Value = serde_json::from_str(&out).unwrap();
        assert_eq!(
            answer,
            serde_json::json!({"hookSpecificOutput": {"hookEventName": name, "additionalContext": "replaced: x.sh"}}),
            "{name}"
        );
    }
    for name in ["BeforeTool", "AfterAgent", "SessionEnd", "BeforeModel"] {
        assert_eq!(dialect.render(name, &reply), None, "{name}");
    }
}

#[test]
fn a_payload_that_is_not_gemini_s_is_still_read_without_a_panic() {
    let (_, dialect) = adapters::for_agent(GEMINI).unwrap();
    assert!(matches!(dialect.read(""), Inbound::Empty));
    match dialect.read("not json") {
        Inbound::Event(event) => assert_eq!(event.moment, Moment::Other),
        other => panic!("{other:?}"),
    }
}
