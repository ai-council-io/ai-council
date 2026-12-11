//! Factory Droid read through the Claude dialect, on payloads Droid 1.25.0 itself handed a recording
//! hook (HK-7.35, 2026-12-02): the public build in a sandbox HOME, no login, on a fake
//! OpenAI-compatible model given as a custom model (`customModels` in `~/.factory/settings.json`),
//! `droid exec --auto high`, one turn that called `Read`, `Execute`, `Create`, `Edit`, `ToolSearch`
//! and Council's MCP tool, its end held once. The sandbox's directories in them are replaced by
//! `/work`; nothing else was written by hand.
//!
//! Every expectation here is a fact of the recording or of the measurement beside it: Droid hands
//! Claude Code's field names under Claude Code's event names, with its own tool names (`Execute`,
//! `Create`) and Claude Code's `file_path`; the answer of a call is a string; no field names the turn
//! or the call; and what reaches the model is what reaches it in Claude Code — plain stdout on the
//! prompt and the session's start, the labelled envelope after a call, a refusal, a held turn's
//! reason — while `systemMessage` reaches the person, on every event.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};
use serde_json::{json, Value};

const DROID: &str = "factory-droid";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(DROID)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(DROID).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> String {
    let (_, dialect) = adapters::for_agent(DROID).unwrap();
    dialect
        .render(event_name, reply)
        .expect("every event renders")
}

fn rendered_json(event_name: &str, reply: &Reply) -> Value {
    let out = rendered(event_name, reply);
    serde_json::from_str(out.trim()).unwrap_or_else(|_| panic!("{event_name}: not JSON: {out:?}"))
}

#[test]
fn every_recorded_event_is_read_at_its_moment() {
    for (name, moment) in [
        ("session-start", Moment::SessionStart),
        ("prompt", Moment::Prompt),
        ("before-execute", Moment::BeforeTool),
        ("after-read", Moment::AfterTool),
        ("stop", Moment::TurnEnd),
        ("session-end", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

#[test]
fn the_session_the_prompt_and_the_record_are_read_and_no_turn_is_made_up() {
    let prompt = event("prompt");
    assert_eq!(prompt.session_id, "c8ef5a1c-329e-4c4e-9587-767bf9337289");
    assert_eq!(prompt.cwd, "/work/cwd");
    assert_eq!(prompt.prompt.as_deref(), Some("do the probe"));
    assert_eq!(prompt.turn_id, "", "Droid names no turn");
    assert_eq!(prompt.permission_mode, "auto-high");
    let before = event("before-read");
    assert_eq!(before.reader.call_id, "", "Droid names no call");
    assert_eq!(
        before.reader.transcript,
        "/work/home/.factory/sessions/-work-cwd/c8ef5a1c-329e-4c4e-9587-767bf9337289.jsonl",
        "Droid names its session record on every event"
    );
}

#[test]
fn each_tool_droid_called_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-execute"),
        ToolKind::Shell {
            command: "echo hi > out.txt".to_owned()
        }
    );
    assert_eq!(
        kind("before-read"),
        ToolKind::Reads {
            path: "/work/cwd/hello.txt".to_owned()
        }
    );
    assert_eq!(
        kind("before-create"),
        ToolKind::Writes {
            paths: vec!["/work/cwd/new.txt".to_owned()]
        }
    );
    assert_eq!(
        kind("before-edit"),
        ToolKind::Writes {
            paths: vec!["/work/cwd/hello.txt".to_owned()]
        }
    );
    assert_eq!(kind("before-tool-search"), ToolKind::Other);
}

#[test]
fn a_finished_call_carries_its_answer_as_the_model_got_it() {
    assert!(event("after-execute")
        .tool
        .unwrap()
        .result
        .starts_with("Command completed successfully"));
    let council = event("after-mcp").tool.unwrap();
    assert_eq!(council.name, "ai-council___list_projects");
    assert_eq!(council.result, "PROJECTS-ANSWER");
}

#[test]
fn the_turn_end_after_a_held_one_is_known() {
    assert!(!event("stop").held_before);
    assert!(event("stop-held").held_before);
}

/// Measured: plain stdout on the prompt and the session's start reaches the model, as in Claude Code.
#[test]
fn text_for_the_model_on_the_prompt_is_plain_stdout() {
    for name in ["UserPromptSubmit", "SessionStart"] {
        assert_eq!(rendered(name, &Reply::text("NOTE")), "NOTE\n", "{name}");
    }
}

/// Measured: after a call the labelled envelope's `additionalContext` reaches the model.
#[test]
fn text_after_a_call_rides_in_the_envelope() {
    let json = rendered_json("PostToolUse", &Reply::text("NOTE"));
    assert_eq!(json["hookSpecificOutput"]["additionalContext"], "NOTE");
    assert_eq!(json["hookSpecificOutput"]["hookEventName"], "PostToolUse");
}

/// Measured: the envelope's refusal reaches the model as the refused call's answer.
#[test]
fn a_refused_call_carries_its_reason() {
    let reply = Reply {
        refusal: Some("ASK THE BASE".to_owned()),
        ..Reply::default()
    };
    let json = rendered_json("PreToolUse", &reply);
    assert_eq!(json["hookSpecificOutput"]["permissionDecision"], "deny");
    assert_eq!(
        json["hookSpecificOutput"]["permissionDecisionReason"],
        "ASK THE BASE"
    );
}

/// Measured: `decision: block` on Stop holds the turn — the reason comes back as the next message.
#[test]
fn a_held_turn_end_carries_its_reason() {
    assert_eq!(
        rendered_json("Stop", &Reply::hold("CHECKLIST")),
        json!({"decision": "block", "reason": "CHECKLIST"})
    );
}

/// Measured: `systemMessage` reaches the person (droid exec's stderr) and not the model.
#[test]
fn a_line_for_the_person_rides_in_system_message() {
    for name in ["SessionStart", "PostToolUse", "Stop"] {
        assert_eq!(
            rendered_json(name, &Reply::said_only("FOR THE PERSON")),
            json!({"systemMessage": "FOR THE PERSON"}),
            "{name}"
        );
    }
}
