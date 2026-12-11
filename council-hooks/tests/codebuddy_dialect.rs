//! CodeBuddy Code read through the Claude dialect, on payloads CodeBuddy 2.188.1 itself handed a
//! recording hook (HK-7.35, part 5, 2026-12-02): the public npm build in a sandbox HOME, no sign-in, on
//! a fake OpenAI-compatible model given as a custom model (`~/.codebuddy/models.json`), one turn that
//! called `Read`, `Bash`, `Write`, `Edit`, `ToolSearch` and Council's MCP tool through
//! `DeferExecuteTool`, its end held once. What was changed by hand is in `tests/payloads/codebuddy/README.md`.
//!
//! Every expectation here is a fact of the recording or of the measurement beside it: CodeBuddy hands
//! Claude Code's field and tool names under Claude Code's event names; the answer of a call is a
//! string, an object (Bash) or a list of content blocks (an MCP tool); a held turn comes back as a new
//! prompt event whose text starts `Stop hook feedback:`; and what reaches the model is what reaches it
//! in Claude Code — plain stdout on the prompt and the session's start, the labelled envelope after a
//! call, a refusal, a held turn's reason — while the envelope's text before a call reaches nothing.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};
use serde_json::{json, Value};

const CODEBUDDY: &str = "codebuddy";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(CODEBUDDY)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(CODEBUDDY).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> String {
    let (_, dialect) = adapters::for_agent(CODEBUDDY).unwrap();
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
        ("before-bash", Moment::BeforeTool),
        ("after-read", Moment::AfterTool),
        ("stop", Moment::TurnEnd),
        ("stop-held", Moment::TurnEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// Recorded: after a held turn CodeBuddy raises the prompt event again, its text the hold's reason
/// behind `Stop hook feedback:`. It continues the turn; it is not something the person typed.
#[test]
fn the_prompt_event_a_held_turn_raises_continues_the_turn() {
    let again = event("prompt-after-hold");
    assert_eq!(again.moment, Moment::Continuation);
    assert_eq!(again.turn_id, event("prompt").turn_id, "the same turn");
}

#[test]
fn the_session_the_prompt_the_turn_and_the_record_are_read() {
    let prompt = event("prompt");
    assert_eq!(prompt.session_id, "01a23682-190d-786c-a801-d0bd16a9179f");
    assert_eq!(prompt.cwd, "/work/cwd");
    assert_eq!(prompt.prompt.as_deref(), Some("do the probe"));
    assert_eq!(prompt.turn_id, "01a2368219d77ed59315fbc10341d574");
    assert_eq!(prompt.permission_mode, "bypassPermissions");
    let before = event("before-read");
    assert_eq!(before.reader.call_id, "call_0");
    assert_eq!(
        before.reader.transcript,
        "/work/home/.codebuddy/projects/work-cwd/01a23682-190d-786c-a801-d0bd16a9179f.jsonl",
        "CodeBuddy names its session record on every event"
    );
    assert_eq!(
        event("session-start").cwd,
        "",
        "the session's start names no directory"
    );
}

#[test]
fn each_tool_codebuddy_called_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-bash"),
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
        kind("before-write"),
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
    assert_eq!(kind("before-defer"), ToolKind::Other);
}

#[test]
fn a_finished_call_carries_its_answer_as_the_model_got_it() {
    assert_eq!(event("after-read").tool.unwrap().result, "   1→hello");
    let council = event("after-mcp").tool.unwrap();
    assert_eq!(council.name, "mcp__ai-council__list_projects");
    assert!(
        council.result.contains("PROJECTS-ANSWER"),
        "{}",
        council.result
    );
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

/// What the program cannot do in CodeBuddy is said, each gap with its kind (HK invariant 11).
#[test]
fn what_codebuddy_lacks_is_named() {
    let lacked: Vec<&str> = adapters::lacks(CODEBUDDY)
        .iter()
        .map(|(hook, _, _)| *hook)
        .collect();
    for hook in [
        "kb-gate:waiver",
        "install-status",
        "agent-telemetry:session-end",
    ] {
        assert!(lacked.contains(&hook), "{hook}: {lacked:?}");
    }
    // the hooks that read CodeBuddy's own session record run there since HK-7.39
    for hook in [
        "kb-gate",
        "kb-marker",
        "context",
        "knowledge-read",
        "recall-trigger",
        "deliver-to-agent",
    ] {
        assert!(!lacked.contains(&hook), "{hook}: {lacked:?}");
    }
}

/// CodeBuddy's own `generation_id` is also a key of Cursor's payload; Cursor runs Claude Code's
/// registrations only, so under CodeBuddy's the key is CodeBuddy's and the hook acts.
#[test]
fn a_key_cursor_also_sends_does_not_make_codebuddy_a_foreign_caller() {
    let (_, dialect) = adapters::for_agent(CODEBUDDY).unwrap();
    assert!(matches!(
        dialect.read(&payload("prompt")),
        Inbound::Event(_)
    ));
    let (_, claude_code) = adapters::for_agent("claude-code").unwrap();
    assert!(
        matches!(claude_code.read(&payload("prompt")), Inbound::StepAside(_)),
        "under Claude Code's registration the same payload is still taken for Cursor's"
    );
}
