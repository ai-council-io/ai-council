//! Crush's dialect, on payloads Crush 0.104.0 itself handed a recording hook (HK-7.17,
//! 2026-11-30): the public build in a sandbox HOME on a fake OpenAI-compatible model, `crush run`,
//! one turn that called `bash`, `write`, `edit` and `view`. The sandbox's directory in them is
//! replaced by `/work`; nothing else was written by hand.
//!
//! Every expectation here is a fact of the recording or of the measurement beside it: Claude Code's
//! field names under Crush's own event names (`TurnStart`, `TurnEnd`), no field naming the turn, no
//! prompt text, `view` naming its file as the model gave it (relative), and a hook's text reaching
//! the model only from the tool events — appended to the tool's answer.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const CRUSH: &str = "crush";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(CRUSH)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(CRUSH).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> Option<String> {
    let (_, dialect) = adapters::for_agent(CRUSH).unwrap();
    dialect.render(event_name, reply)
}

#[test]
fn every_recorded_event_is_read_at_its_moment() {
    for (name, moment) in [
        ("session-start", Moment::SessionStart),
        ("turn-start", Moment::Prompt),
        ("before-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("turn-end", Moment::TurnEnd),
        ("session-end", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// Crush hands no turn id and no prompt text: a hook that keys by the turn or measures the prompt
/// finds nothing to read, rather than another field taken for it.
#[test]
fn the_session_is_read_and_no_turn_or_prompt_is_made_up() {
    let start = event("turn-start");
    assert_eq!(start.session_id, "2b6bf2c4-c977-4c3d-ae8d-66b4d8a194cc");
    assert_eq!(start.cwd, "/work/cwd");
    assert_eq!(start.turn_id, "");
    assert_eq!(start.prompt, None);
    assert_eq!(event("before-shell").reader.call_id, "call_0");
}

#[test]
fn each_tool_crush_called_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-shell"),
        ToolKind::Shell {
            command: "echo hello-from-bash".to_owned()
        }
    );
    let probe = ToolKind::Writes {
        paths: vec!["/work/cwd/probe.txt".to_owned()],
    };
    assert_eq!(kind("before-write"), probe);
    assert_eq!(kind("before-edit"), probe);
    assert_eq!(
        kind("before-view"),
        ToolKind::Reads {
            path: "/work/cwd/probe.txt".to_owned()
        },
        "view names its file relative to the session, as the model gave it"
    );
}

#[test]
fn a_finished_call_carries_its_answer() {
    let tool = event("after-view").tool.unwrap();
    assert!(tool.result.contains("1|two"), "{}", tool.result);
}

/// Measured: Crush appends a tool event's `additionalContext` to the tool's answer; what a hook
/// prints on SessionStart, TurnStart or TurnEnd reaches no model request.
#[test]
fn text_reaches_the_model_from_the_tool_events_only() {
    let reply = Reply {
        context: "NOTE".to_owned(),
        ..Reply::default()
    };
    for name in ["PreToolUse", "PostToolUse"] {
        let out = rendered(name, &reply).expect("a tool event carries text");
        let json: serde_json::Value = serde_json::from_str(out.trim()).unwrap();
        assert_eq!(json["hookSpecificOutput"]["additionalContext"], "NOTE");
        assert_eq!(json["hookSpecificOutput"]["hookEventName"], name);
    }
    for name in ["SessionStart", "TurnStart", "TurnEnd", "SessionEnd"] {
        assert_eq!(rendered(name, &reply), None, "{name}");
    }
}

/// Measured: `decision: block` on TurnEnd does not hold the turn — Crush only observes it — so a
/// hold is never printed as if it worked.
#[test]
fn a_held_turn_end_is_not_rendered() {
    let reply = Reply {
        hold: Some("CHECKLIST".to_owned()),
        ..Reply::default()
    };
    assert_eq!(rendered("TurnEnd", &reply), None);
}

#[test]
fn nothing_to_say_prints_nothing_on_a_tool_event() {
    assert_eq!(
        rendered("PostToolUse", &Reply::default()).as_deref(),
        Some("")
    );
}
