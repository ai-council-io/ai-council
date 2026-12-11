//! Devin read through the Claude dialect, on payloads written from Devin's documentation and the
//! field names in its binary (Devin CLI 3000.16.11, read 2026-12-02), NOT recorded: Devin runs no
//! hook before its sign-in, and there is no Devin account to sign in with (HK-7.35, decision HK-D22
//! — the exception HK-D14 made for Cursor). `tests/payloads/devin/README.md` names the sources.
//!
//! Every expectation here is a statement of that documentation: Claude Code's event and field names,
//! Devin's own tool names (`exec`, `read`, `write`, `edit`, `mcp__<server>__<tool>`), `file_path` on a
//! file tool, `tool_response` as `{success, output, error}`; text reaches the agent's context only in a
//! `hookSpecificOutput` envelope on the prompt, the session's start and after a call, and a refusal and
//! a held turn ride in a top-level `decision: block`.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};
use serde_json::{json, Value};

const DEVIN: &str = "devin";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(DEVIN)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(DEVIN).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> Value {
    let (_, dialect) = adapters::for_agent(DEVIN).unwrap();
    let out = dialect
        .render(event_name, reply)
        .expect("every event renders");
    serde_json::from_str(out.trim()).unwrap_or_else(|_| panic!("{event_name}: not JSON: {out:?}"))
}

#[test]
fn every_documented_event_is_read_at_its_moment() {
    for (name, moment) in [
        ("session-start", Moment::SessionStart),
        ("prompt", Moment::Prompt),
        ("before-exec", Moment::BeforeTool),
        ("after-read", Moment::AfterTool),
        ("stop", Moment::TurnEnd),
        ("session-end", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

#[test]
fn the_session_the_turn_and_the_prompt_are_read() {
    let prompt = event("prompt");
    assert_eq!(prompt.session_id, "5d1e0a3c-7f42-4b8e-9c61-2a9f3e0b7d14");
    assert_eq!(prompt.cwd, "/work/cwd");
    assert_eq!(prompt.prompt.as_deref(), Some("do the probe"));
    assert_eq!(prompt.turn_id, "b71e9d40-3a2c-4f5e-8d17-6c0e9a4b2f81");
    assert_eq!(
        event("session-start").turn_id,
        "",
        "no prompt_id before the first prompt"
    );
    assert_eq!(event("after-exec").reader.call_id, "toolu_1");
}

#[test]
fn each_tool_devin_calls_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-exec"),
        ToolKind::Shell {
            command: "echo hi > shell.txt".to_owned()
        }
    );
    assert_eq!(
        kind("after-read"),
        ToolKind::Reads {
            path: "/work/cwd/probe.py".to_owned()
        }
    );
    for name in ["after-write", "after-edit"] {
        let ToolKind::Writes { paths } = kind(name) else {
            panic!("{name}: not a write");
        };
        assert_eq!(paths.len(), 1, "{name}");
        assert!(paths[0].starts_with("/work/cwd/"), "{name}: {paths:?}");
    }
}

#[test]
fn a_finished_call_carries_the_output_the_model_got() {
    assert_eq!(event("after-read").tool.unwrap().result, "print('probe')\n");
    let council = event("after-mcp-write").tool.unwrap();
    assert_eq!(council.name, "mcp__ai-council__store_knowledge");
    assert_eq!(council.result, "<stored fqn=\"knowledge/note/abc\"/>");
}

#[test]
fn the_turn_end_after_a_held_one_is_known() {
    assert!(!event("stop").held_before);
    assert!(event("stop-held").held_before);
}

/// Devin's own registration is Devin's: the step-aside that keeps Claude Code's registration out of
/// a Devin session is not this agent's.
#[test]
fn its_own_registration_does_not_step_aside() {
    let (_, dialect) = adapters::for_agent(DEVIN).unwrap();
    assert!(matches!(
        dialect.read(&payload("prompt")),
        Inbound::Event(_)
    ));
}

/// Documented: `hookSpecificOutput.additionalContext`, tagged with the event's name, is injected into
/// the agent's context on these three events. Plain stdout is not documented, and the binary says
/// "Hook output is not a JSON hook output object".
#[test]
fn text_for_the_model_rides_in_the_labelled_envelope() {
    for name in ["UserPromptSubmit", "SessionStart", "PostToolUse"] {
        assert_eq!(
            rendered(name, &Reply::text("NOTE")),
            json!({"hookSpecificOutput": {"hookEventName": name, "additionalContext": "NOTE"}}),
            "{name}"
        );
    }
}

/// Documented for PreToolUse only as `updatedInput`, so text beside a call before it runs is not
/// printed: it could reach nothing, or the agent's reader could fail on it.
#[test]
fn text_before_a_call_is_not_printed() {
    let (_, dialect) = adapters::for_agent(DEVIN).unwrap();
    assert_eq!(
        dialect
            .render("PreToolUse", &Reply::text("NOTE"))
            .as_deref(),
        Some("")
    );
}

/// Documented: a top-level `decision: block` with its `reason` denies the call.
#[test]
fn a_refused_call_carries_its_reason_as_a_block() {
    let reply = Reply {
        refusal: Some("ASK THE BASE".to_owned()),
        ..Reply::default()
    };
    assert_eq!(
        rendered("PreToolUse", &reply),
        json!({"decision": "block", "reason": "ASK THE BASE"})
    );
}

/// Documented: `decision: block` on Stop keeps the agent going with the reason.
#[test]
fn a_held_turn_end_carries_its_reason() {
    assert_eq!(
        rendered("Stop", &Reply::hold("CHECKLIST")),
        json!({"decision": "block", "reason": "CHECKLIST"})
    );
}

/// No channel from a hook to the person is documented, so a line meant for the person alone is not
/// printed, where it could only reach the model or fail the hook.
#[test]
fn nothing_for_the_model_prints_nothing() {
    let (_, dialect) = adapters::for_agent(DEVIN).unwrap();
    for name in [
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "Stop",
        "SessionStart",
        "SessionEnd",
    ] {
        assert_eq!(
            dialect.render(name, &Reply::default()).as_deref(),
            Some(""),
            "{name}"
        );
        assert_eq!(
            dialect
                .render(name, &Reply::said_only("FOR THE PERSON"))
                .as_deref(),
            Some(""),
            "{name}"
        );
    }
}

/// What is not checked live is said beside what the agent lacks (HK-D22, invariant 11), the way it is
/// said of Cursor; an agent whose hooks were recorded says nothing of the kind.
#[test]
fn the_hooks_level_says_it_was_not_checked_live() {
    let said = adapters::unverified(DEVIN).expect("Devin's hooks are not checked live");
    assert!(said.contains("documentation"), "{said}");
    for checked in ["claude-code", "codex", "factory-droid", "copilot-cli"] {
        assert_eq!(adapters::unverified(checked), None, "{checked}");
    }
}

/// A payload the profile does not know is an event of no moment, so no hook acts on it (HK-D22).
#[test]
fn a_payload_it_does_not_know_moves_no_hook() {
    let (_, dialect) = adapters::for_agent(DEVIN).unwrap();
    let Inbound::Event(read) = dialect.read(r#"{"hook_event_name":"PostCompaction"}"#) else {
        panic!("not an event");
    };
    assert_eq!(read.moment, Moment::Other);
    assert!(read.tool.is_none());
}
