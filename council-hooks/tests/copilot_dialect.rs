//! GitHub Copilot CLI read through the Claude dialect, on payloads Copilot CLI 1.0.118 itself handed
//! a recording hook (HK-7.35, 2026-12-02): the public build in a sandbox HOME, offline on a fake
//! OpenAI-compatible model (`COPILOT_PROVIDER_BASE_URL`), `copilot -p`, one turn that called `bash`,
//! `view`, `create` and `edit`, and one that called Council's MCP tool. The sandbox's directory in
//! them is replaced by `/work`; nothing else was written by hand.
//!
//! Every expectation here is a fact of the recording or of the measurement beside it: under Claude
//! Code's event names Copilot hands Claude Code's field names and Claude Code's tool names (`Bash`,
//! `Read`, `Write`, `Edit`), but its own tool input (`path`, relative as the model gave it) and its
//! own tool answer (`tool_result.text_result_for_llm`); no field names the turn; and what reaches
//! the model is a top-level `additionalContext` — plain stdout on the prompt reaches nothing.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};
use serde_json::Value;

const COPILOT: &str = "copilot-cli";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(COPILOT)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(COPILOT).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> Value {
    let (_, dialect) = adapters::for_agent(COPILOT).unwrap();
    let out = dialect
        .render(event_name, reply)
        .expect("every event renders");
    serde_json::from_str(out.trim()).unwrap_or_else(|_| panic!("{event_name}: not JSON: {out:?}"))
}

#[test]
fn every_recorded_event_is_read_at_its_moment() {
    for (name, moment) in [
        ("session-start", Moment::SessionStart),
        ("prompt", Moment::Prompt),
        ("prompt-after-hold", Moment::Prompt),
        ("before-bash", Moment::BeforeTool),
        ("after-read", Moment::AfterTool),
        ("stop", Moment::TurnEnd),
        ("session-end", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

#[test]
fn the_session_and_the_prompt_are_read_and_no_turn_is_made_up() {
    let prompt = event("prompt");
    assert_eq!(prompt.session_id, "00000000-0000-4000-8000-000000000209");
    assert_eq!(prompt.cwd, "/work/cwd");
    assert_eq!(prompt.prompt.as_deref(), Some("do the probe"));
    assert_eq!(prompt.turn_id, "");
    assert_eq!(event("before-read").reader.call_id, "call_1");
}

#[test]
fn each_tool_copilot_called_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-bash"),
        ToolKind::Shell {
            command: "echo hi > shell.txt".to_owned()
        }
    );
    assert_eq!(
        kind("before-read"),
        ToolKind::Reads {
            path: "/work/cwd/hello.txt".to_owned()
        },
        "view names its file by `path`, relative to the session, as the model gave it"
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
}

#[test]
fn a_finished_call_carries_its_answer_as_the_model_got_it() {
    assert_eq!(event("after-read").tool.unwrap().result, "hello\n");
    let council = event("after-mcp").tool.unwrap();
    assert_eq!(council.name, "ai-council-list_projects");
    assert_eq!(council.result, "PROJECTS-ANSWER");
}

#[test]
fn the_turn_end_after_a_held_one_is_known() {
    assert!(!event("stop").held_before);
    assert!(event("stop-held").held_before);
}

/// Measured: a top-level `additionalContext` reaches the model from the prompt, the session's start
/// and both tool events; Claude Code's plain stdout on the prompt reaches nothing.
#[test]
fn text_for_the_model_rides_in_a_top_level_additional_context() {
    for name in [
        "UserPromptSubmit",
        "SessionStart",
        "PreToolUse",
        "PostToolUse",
    ] {
        let json = rendered(name, &Reply::text("NOTE"));
        assert_eq!(
            json,
            serde_json::json!({"additionalContext": "NOTE"}),
            "{name}"
        );
    }
}

/// Measured: Copilot hands the reason to the model as the refused call's answer ("Denied by
/// preToolUse hook: …").
#[test]
fn a_refused_call_carries_its_reason() {
    let reply = Reply {
        refusal: Some("ASK THE BASE".to_owned()),
        ..Reply::default()
    };
    let json = rendered("PreToolUse", &reply);
    assert_eq!(json["permissionDecision"], "deny");
    assert_eq!(json["permissionDecisionReason"], "ASK THE BASE");
}

/// Measured: `decision: block` on Stop holds the turn — the reason comes back as the next message.
#[test]
fn a_held_turn_end_carries_its_reason() {
    let json = rendered("Stop", &Reply::hold("CHECKLIST"));
    assert_eq!(
        json,
        serde_json::json!({"decision": "block", "reason": "CHECKLIST"})
    );
}

/// No channel from a hook to the person in `copilot -p` is measured, so a line meant for the person
/// alone is not printed where it could reach the model.
#[test]
fn nothing_for_the_model_prints_nothing() {
    let (_, dialect) = adapters::for_agent(COPILOT).unwrap();
    for name in ["UserPromptSubmit", "PreToolUse", "Stop", "SessionStart"] {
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
