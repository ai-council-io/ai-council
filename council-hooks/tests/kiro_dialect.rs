//! Kiro read through the Claude dialect, on payloads written from the agent engine Kiro CLI 3.8.1
//! carries in its binary and from kiro.dev's documentation (read 2026-12-02), NOT recorded: Kiro runs
//! no turn before its sign-in, and there is no Kiro account to sign in with (HK-7.35, decision HK-D22
//! — the exception HK-D14 made for Cursor). `tests/payloads/kiro/README.md` names the sources.
//!
//! Every expectation here is a statement of that code: Claude Code's event and field names, Kiro's own
//! tool names (`execute_bash`, `fs_write`, `fs_append`, `str_replace`, `read_file`,
//! `mcp_<server>_<tool>`), `path` on a file tool, `tool_response` the text the tool answered; plain
//! stdout reaches the model on the session's start and the prompt only, a refusal rides in
//! `hookSpecificOutput.permissionDecision`, a held turn in a top-level `decision: block`, and what a
//! hook prints after a call or at the session's end reaches nothing.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::channel::Channel;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};
use serde_json::{json, Value};

const KIRO: &str = "kiro";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(KIRO)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(KIRO).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn printed(event_name: &str, reply: &Reply) -> String {
    let (_, dialect) = adapters::for_agent(KIRO).unwrap();
    dialect
        .render(event_name, reply)
        .expect("every event renders")
}

fn rendered(event_name: &str, reply: &Reply) -> Value {
    let out = printed(event_name, reply);
    serde_json::from_str(out.trim()).unwrap_or_else(|_| panic!("{event_name}: not JSON: {out:?}"))
}

#[test]
fn every_event_kiro_hands_a_hook_is_read_at_its_moment() {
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
fn the_session_and_the_prompt_are_read() {
    let prompt = event("prompt");
    assert_eq!(prompt.session_id, "3f8c2a91-6d4e-4b7a-9e15-0c2d7f4a8b63");
    assert_eq!(prompt.cwd, "/work/cwd");
    assert_eq!(prompt.prompt.as_deref(), Some("do the probe"));
}

#[test]
fn each_tool_kiro_calls_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-exec"),
        ToolKind::Shell {
            command: "ls -la".to_owned()
        }
    );
    assert_eq!(
        kind("after-read"),
        ToolKind::Reads {
            path: "/work/cwd/src/main.rs".to_owned()
        }
    );
    for (name, path) in [
        ("after-write", "/work/cwd/probe.py"),
        ("after-replace", "/work/cwd/probe.py"),
        ("after-append", "/work/cwd/notes.md"),
    ] {
        assert_eq!(
            kind(name),
            ToolKind::Writes {
                paths: vec![path.to_owned()]
            },
            "{name}"
        );
    }
}

#[test]
fn a_finished_call_carries_the_text_the_tool_answered() {
    assert_eq!(event("after-read").tool.unwrap().result, "fn main() {}\n");
    let council = event("after-mcp-write").tool.unwrap();
    assert_eq!(council.name, "mcp_ai_council_store_knowledge");
    assert_eq!(council.result, "<stored fqn=\"knowledge/note/abc\"/>");
}

/// Kiro's own registration is Kiro's: no step-aside of another agent's applies to it.
#[test]
fn its_own_registration_does_not_step_aside() {
    let (_, dialect) = adapters::for_agent(KIRO).unwrap();
    assert!(matches!(
        dialect.read(&payload("prompt")),
        Inbound::Event(_)
    ));
}

/// Kiro sends a hook's stdout to the model on exit 0 at the session's start and on the prompt
/// (`exitEffect`: `stdout`, `prompt-decision`) — plain text, no envelope.
#[test]
fn text_for_the_model_is_plain_stdout_at_the_start_and_on_the_prompt() {
    for name in ["SessionStart", "UserPromptSubmit"] {
        assert_eq!(printed(name, &Reply::text("NOTE")), "NOTE\n", "{name}");
    }
}

/// After a call and at the session's end Kiro reads nothing a hook prints, and before a call only a
/// JSON permission decision: text there is not printed.
#[test]
fn text_where_kiro_reads_none_is_not_printed() {
    for name in ["PreToolUse", "PostToolUse", "SessionEnd", "Stop"] {
        assert_eq!(printed(name, &Reply::text("NOTE")), "", "{name}");
    }
}

/// Kiro reads a PreToolUse hook's stdout as `hookSpecificOutput.permissionDecision` on exit 0.
#[test]
fn a_refused_call_carries_its_reason_as_a_permission_decision() {
    let reply = Reply {
        refusal: Some("ASK THE BASE".to_owned()),
        ..Reply::default()
    };
    assert_eq!(
        rendered("PreToolUse", &reply),
        json!({"hookSpecificOutput": {
            "permissionDecision": "deny",
            "permissionDecisionReason": "ASK THE BASE",
        }})
    );
}

/// Kiro reads a Stop hook's stdout as a stop decision: `decision: block` keeps the agent working.
#[test]
fn a_held_turn_end_carries_its_reason() {
    assert_eq!(
        rendered("Stop", &Reply::hold("CHECKLIST")),
        json!({"decision": "block", "reason": "CHECKLIST"})
    );
}

/// No channel from a hook to the person is found, so a line meant for the person alone is not
/// printed, where on the start or the prompt it would reach the model instead.
#[test]
fn nothing_for_the_model_prints_nothing() {
    for name in [
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "Stop",
        "SessionStart",
        "SessionEnd",
    ] {
        assert_eq!(printed(name, &Reply::default()), "", "{name}");
        assert_eq!(
            printed(name, &Reply::said_only("FOR THE PERSON")),
            "",
            "{name}"
        );
    }
}

/// From 30 000 UTF-16 units Kiro puts a hook's text in a file and hands the model its head, its tail
/// and the path (`CHAR_THRESHOLD`), so what Council says there is asked to fit under that.
#[test]
fn the_text_a_hook_hands_over_is_kept_under_the_size_kiro_moves_to_a_file() {
    let (_, dialect) = adapters::for_agent(KIRO).unwrap();
    let channels = dialect
        .channels()
        .expect("Kiro's channel is read from its code");
    assert_eq!(channels.hold, Some(Channel::utf16(29_000)));
    assert_eq!(channels.beside, Channel::utf16(29_000));
    assert_eq!(channels.wide, None);
}

/// What is not checked live is said beside what the agent lacks (HK-D22, invariant 11).
#[test]
fn the_hooks_level_says_it_was_not_checked_live() {
    let said = adapters::unverified(KIRO).expect("Kiro's hooks are not checked live");
    assert!(said.contains("documentation"), "{said}");
}

/// A payload the profile does not know is an event of no moment, so no hook acts on it (HK-D22).
#[test]
fn a_payload_it_does_not_know_moves_no_hook() {
    let (_, dialect) = adapters::for_agent(KIRO).unwrap();
    let Inbound::Event(read) = dialect.read(r#"{"hook_event_name":"PostFileSave"}"#) else {
        panic!("not an event");
    };
    assert_eq!(read.moment, Moment::Other);
    assert!(read.tool.is_none());
}
