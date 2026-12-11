//! Kimi Code read through the Claude dialect, on payloads Kimi Code CLI 2.8.1 itself handed a
//! recording hook (HK-7.35, part 8, 2026-12-02): the public npm build in a sandbox HOME, no sign-in, on
//! a fake OpenAI-compatible model given as Kimi's own provider, one turn that called `Write`, `Read`,
//! `Edit`, `Bash` and Council's MCP tool. What was changed by hand is in
//! `tests/payloads/kimi-code/README.md`.
//!
//! Every expectation here is a fact of the recording or of Kimi's own code read beside it: Claude Code's
//! event, field and tool names with snake_case keys of Kimi's own; the prompt as a list of content
//! parts; a file tool's `path` as the model gave it, often relative; the answer of a call in
//! `tool_output`. What reaches the model is narrower than in Claude Code — the prompt's plain stdout, a
//! refusal before a call and a held turn's reason, both read by Kimi only as `hookSpecificOutput`'s
//! permission decision; `decision: block` and `additionalContext` are read nowhere.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};
use serde_json::{json, Value};

const KIMI: &str = "kimi-code";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(KIMI)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(KIMI).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> String {
    let (_, dialect) = adapters::for_agent(KIMI).unwrap();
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
        ("after-refused", Moment::Other),
        ("stop", Moment::TurnEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// Recorded: Kimi hands the prompt as a list of content parts, `[{type: text, text}]`.
#[test]
fn the_prompt_is_read_from_its_parts() {
    assert_eq!(
        event("prompt").prompt.as_deref(),
        Some("list the projects and edit a file")
    );
}

#[test]
fn the_session_the_directory_the_turn_and_the_call_are_read() {
    let prompt = event("prompt");
    assert_eq!(
        prompt.session_id,
        "session_eed2eaf1-2b4b-4840-a6be-2a1834def193"
    );
    assert_eq!(prompt.cwd, "/work/cwd");
    assert_eq!(
        event("session-start").cwd,
        "/work/cwd",
        "every event names it"
    );
    assert_eq!(event("stop").turn_id, "0");
    assert_eq!(event("before-read").reader.call_id, "call_1");
    assert_eq!(
        event("before-read").reader.transcript,
        "",
        "Kimi names no session record"
    );
    assert!(!event("stop").held_before);
}

/// Recorded: a file tool's `path` as the model gave it — relative here — is the session's file.
#[test]
fn each_tool_kimi_called_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-bash"),
        ToolKind::Shell {
            command: "echo smoke > s.txt".to_owned()
        }
    );
    assert_eq!(
        kind("before-read"),
        ToolKind::Reads {
            path: "/work/cwd/a.txt".to_owned()
        }
    );
    for name in ["before-write", "before-edit"] {
        assert_eq!(
            kind(name),
            ToolKind::Writes {
                paths: vec!["/work/cwd/a.txt".to_owned()]
            },
            "{name}"
        );
    }
    assert_eq!(kind("before-mcp"), ToolKind::Other);
}

#[test]
fn a_finished_call_carries_its_answer_as_the_model_got_it() {
    assert_eq!(event("after-read").tool.unwrap().result, "1\tone");
    let council = event("after-mcp").tool.unwrap();
    assert_eq!(council.name, "mcp__ai-council__list_projects");
    assert_eq!(council.result, "PROJECTS-ANSWER");
}

/// Measured: plain stdout on the prompt reaches the model (in `<hook_result>`) and the person.
#[test]
fn text_for_the_model_on_the_prompt_is_plain_stdout() {
    assert_eq!(rendered("UserPromptSubmit", &Reply::text("NOTE")), "NOTE\n");
}

/// Measured and read in Kimi's code: nothing a hook prints at the session's start, before a call
/// (but a refusal) or after a call reaches anyone, so nothing is printed there.
#[test]
fn text_where_kimi_reads_nothing_is_not_printed() {
    for name in ["SessionStart", "PreToolUse", "PostToolUse", "SessionEnd"] {
        assert_eq!(rendered(name, &Reply::text("NOTE")), "", "{name}");
        assert_eq!(rendered(name, &Reply::said_only("LINE")), "", "{name}");
    }
}

/// Measured: the permission decision's reason reaches the model as the refused call's answer.
#[test]
fn a_refused_call_carries_its_reason() {
    let reply = Reply {
        refusal: Some("ASK THE BASE".to_owned()),
        ..Reply::default()
    };
    assert_eq!(
        rendered_json("PreToolUse", &reply),
        json!({"hookSpecificOutput": {
            "permissionDecision": "deny",
            "permissionDecisionReason": "ASK THE BASE",
        }})
    );
}

/// Measured: Kimi holds a turn's end on a permission decision of `deny` — its reason is the next
/// message in Kimi's window — and reads `decision: block` nowhere.
#[test]
fn a_held_turn_end_carries_its_reason_as_a_refusal() {
    assert_eq!(
        rendered_json("Stop", &Reply::hold("CHECKLIST")),
        json!({"hookSpecificOutput": {
            "permissionDecision": "deny",
            "permissionDecisionReason": "CHECKLIST",
        }})
    );
    assert_eq!(rendered("Stop", &Reply::said_only("LINE")), "");
}

/// What the program cannot do in Kimi Code is said, each gap with its kind (HK invariant 11).
#[test]
fn what_kimi_lacks_is_named() {
    let lacked: Vec<&str> = adapters::lacks(KIMI)
        .iter()
        .map(|(hook, _, _)| *hook)
        .collect();
    for hook in [
        "kb-gate:waiver",
        "install-status",
        "knowledge-tree:long-answers",
        "completion-check:print-mode",
        "agent-telemetry:session-end",
    ] {
        assert!(lacked.contains(&hook), "{hook}: {lacked:?}");
    }
    // Kimi's own session record is read since HK-7.40: the hooks that judge by it run here.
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
