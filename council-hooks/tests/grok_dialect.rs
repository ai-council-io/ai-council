//! Grok Build's dialect, on payloads Grok 1.0.92 itself handed a recording hook (HK-6.3,
//! 2026-11-22): the public build in a sandbox HOME on a fake Anthropic Messages model, one turn that
//! called `run_terminal_command`, `write`, `search_replace` and `read_file`. Machine paths in them
//! are replaced by `/work` and `/home`; nothing else was written by hand.
//!
//! Every expectation here is a fact of the recording: the event is `hookEventName` in snake_case,
//! the turn is `promptId`, `read_file` names its file `target_file`, and Stop runs twice — at the
//! end of the turn (`reason: end_turn`) and again when the session closes (`reason: shutdown`).

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const GROK: &str = "grok-build";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(GROK)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(GROK).unwrap();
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
        ("stop-end-turn", Moment::TurnEnd),
        ("session-end", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// The second Stop comes when the session closes, after SessionEnd: it is not the end of a turn,
/// and a hook that held the turn on it would hold a session that is already gone.
#[test]
fn the_stop_grok_sends_when_the_session_closes_is_not_the_end_of_a_turn() {
    let closing = event("stop-shutdown");
    assert_ne!(closing.moment, Moment::TurnEnd);
    assert_eq!(closing.name, "stop");
}

#[test]
fn the_session_and_the_turn_are_read_from_grok_s_own_fields() {
    let prompt = event("prompt");
    assert_eq!(prompt.session_id, "01a2049c-86a3-7b61-97cd-df933e11d798");
    assert_eq!(prompt.turn_id, "d0da009c-7c1c-4a7d-956b-a217fe095626");
    assert_eq!(prompt.permission_mode, "bypassPermissions");
    assert_eq!(event("stop-end-turn").turn_id, prompt.turn_id);
}

#[test]
fn each_tool_grok_called_is_read_for_what_it_does() {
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
    assert_eq!(kind("before-search-replace"), notes);
    assert_eq!(
        kind("before-read-file"),
        ToolKind::Reads {
            path: "/work/probe.txt".to_owned()
        }
    );
    assert_eq!(
        event("after-shell").tool.unwrap().name,
        "run_terminal_command"
    );
}

/// Measured on 1.0.92: what a hook prints on SessionStart or UserPromptSubmit reaches no model
/// request, as plain text or in the envelope; on the tool events the envelope's text does.
#[test]
fn only_the_tool_events_carry_text_to_the_model() {
    let (_, dialect) = adapters::for_agent(GROK).unwrap();
    let reply = Reply::text("replaced: x.sh".to_owned());
    for name in ["session_start", "user_prompt_submit", "stop", "session_end"] {
        assert_eq!(dialect.render(name, &reply), None, "{name}");
    }
    for (name, claude_name) in [
        ("pre_tool_use", "PreToolUse"),
        ("post_tool_use", "PostToolUse"),
    ] {
        let out = dialect.render(name, &reply).expect(name);
        let answer: serde_json::Value = serde_json::from_str(&out).unwrap();
        assert_eq!(answer["hookSpecificOutput"]["hookEventName"], claude_name);
        assert_eq!(
            answer["hookSpecificOutput"]["additionalContext"],
            "replaced: x.sh"
        );
    }
}

#[test]
fn a_payload_that_is_not_grok_s_is_still_read_without_a_panic() {
    let (_, dialect) = adapters::for_agent(GROK).unwrap();
    assert!(matches!(dialect.read(""), Inbound::Empty));
    match dialect.read("not json") {
        Inbound::Event(event) => assert_eq!(event.moment, Moment::Other),
        other => panic!("{other:?}"),
    }
}
