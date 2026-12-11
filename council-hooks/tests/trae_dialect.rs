//! Trae read through the Claude dialect, on payloads written from TRAE's hook documentation and the
//! agent Trae 3.6.24 carries — NOT recorded: Trae runs no turn before its sign-in (HK-7.35, part 7,
//! decision HK-D23; `tests/payloads/trae/README.md` says what each field rests on).
//!
//! Every expectation here is a fact of that documentation or code: Claude Code's event and field
//! names, the standardized tool names `RunCommand`, `Read`, `Write`, `Edit`; plain stdout reaches the
//! model at the session's start and on the prompt, `hookSpecificOutput.additionalContext` on every
//! event, a refusal as `permissionDecision: deny`, a held turn as `decision: block` with its reason
//! as the next query. No line for the person alone is documented, so none is printed.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};
use serde_json::{json, Value};

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads/trae")
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event_of(agent: &str, name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(agent).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{agent} {name}: not an event: {other:?}"),
    }
}

fn event(name: &str) -> Event {
    event_of("trae", name)
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> String {
    let (_, dialect) = adapters::for_agent("trae").unwrap();
    dialect
        .render(event_name, reply)
        .expect("every event renders")
}

fn rendered_json(event_name: &str, reply: &Reply) -> Value {
    let out = rendered(event_name, reply);
    serde_json::from_str(out.trim()).unwrap_or_else(|_| panic!("{event_name}: not JSON: {out:?}"))
}

#[test]
fn every_documented_event_is_read_at_its_moment_by_trae_and_trae_cn() {
    for agent in ["trae", "trae-cn"] {
        for (name, moment) in [
            ("session-start", Moment::SessionStart),
            ("prompt", Moment::Prompt),
            ("before-run-command", Moment::BeforeTool),
            ("after-read", Moment::AfterTool),
            ("stop", Moment::TurnEnd),
        ] {
            assert_eq!(event_of(agent, name).moment, moment, "{agent} {name}");
        }
    }
}

#[test]
fn the_session_the_directory_the_prompt_and_the_call_are_read() {
    let prompt = event("prompt");
    assert_eq!(prompt.session_id, "0d4c5f8e-trae-session-from-the-docs");
    assert_eq!(prompt.cwd, "/work/cwd");
    assert_eq!(prompt.prompt.as_deref(), Some("list the projects"));
    assert_eq!(event("before-read").reader.call_id, "toolcall-4");
    assert!(!event("stop").held_before);
    assert!(event("stop-held").held_before, "stop_hook_active");
}

#[test]
fn each_tool_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-run-command"),
        ToolKind::Shell {
            command: "echo hi > out.txt".to_owned()
        }
    );
    assert_eq!(
        kind("before-read"),
        ToolKind::Reads {
            path: "/work/cwd/new.txt".to_owned()
        }
    );
    for name in ["before-write", "before-edit"] {
        assert_eq!(
            kind(name),
            ToolKind::Writes {
                paths: vec!["/work/cwd/new.txt".to_owned()]
            },
            "{name}"
        );
    }
    assert_eq!(kind("before-mcp"), ToolKind::Other);
}

#[test]
fn a_finished_call_carries_the_text_of_its_answer() {
    let council = event("after-mcp").tool.unwrap();
    assert_eq!(council.name, "mcp__ai-council__list_projects");
    assert!(
        council.result.contains("PROJECTS-ANSWER"),
        "{}",
        council.result
    );
}

/// Documented: plain stdout reaches the model at the session's start and on the prompt.
#[test]
fn text_on_the_prompt_and_the_session_s_start_is_plain_stdout() {
    for name in ["UserPromptSubmit", "SessionStart"] {
        assert_eq!(rendered(name, &Reply::text("NOTE")), "NOTE\n", "{name}");
    }
}

/// Documented: `hookSpecificOutput.additionalContext` reaches the model on the tool events.
#[test]
fn text_beside_a_call_rides_in_the_envelope() {
    for name in ["PreToolUse", "PostToolUse"] {
        assert_eq!(
            rendered_json(name, &Reply::text("NOTE")),
            json!({"hookSpecificOutput": {"hookEventName": name, "additionalContext": "NOTE"}}),
            "{name}"
        );
    }
}

#[test]
fn a_refused_call_carries_its_reason() {
    let reply = Reply {
        refusal: Some("ASK THE BASE".to_owned()),
        ..Reply::default()
    };
    assert_eq!(
        rendered_json("PreToolUse", &reply),
        json!({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "ASK THE BASE",
        }})
    );
}

/// Documented: `decision: block` holds the turn, and the reason is the agent's next query.
#[test]
fn a_held_turn_end_carries_its_reason() {
    assert_eq!(
        rendered_json("Stop", &Reply::hold("CHECKLIST")),
        json!({"decision": "block", "reason": "CHECKLIST"})
    );
}

/// No channel to the person alone is documented: a line for the person prints nothing anywhere.
#[test]
fn a_line_for_the_person_alone_is_not_printed() {
    for name in [
        "SessionStart",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "Stop",
    ] {
        assert_eq!(rendered(name, &Reply::said_only("LINE")), "", "{name}");
    }
}

/// Built from documentation, and said to be (HK-D23); what it lacks is named (HK invariant 11).
#[test]
fn trae_is_said_to_be_unchecked_and_what_it_lacks_is_named() {
    for agent in ["trae", "trae-cn"] {
        assert!(adapters::unverified(agent).is_some(), "{agent}");
        let lacked: Vec<&str> = adapters::lacks(agent)
            .iter()
            .map(|(hook, _, _)| *hook)
            .collect();
        for hook in [
            "kb-gate",
            "context",
            "deliver-to-agent",
            "install-status",
            "agent-telemetry:session-end",
        ] {
            assert!(lacked.contains(&hook), "{agent} {hook}: {lacked:?}");
        }
    }
}
