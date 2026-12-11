//! The `amp` dialect, built from Amp's plugin types (`@ampcode/plugin`), its plugin documentation and the
//! code of its plugin runtime (HK-7.35 part 10, HK-D24): no Amp turn runs without an Amp account, so no
//! payload here comes from a turn. The payloads are what Council's own plugin
//! (`scripts/hooks/ai-council-conventions/amp_plugin/ai-council.js`) handed a recording program when it
//! ran inside Amp's own plugin runtime (`plugin-runtime.ts` of Amp CLI 0.0.1796227245, run by the Amp
//! binary) and was sent events in the shape the types declare; the shell command and the changed files
//! in them are what Amp's own helpers (`shellCommandFromToolCall`, `filesModifiedByToolCall`) said. The
//! workspace is replaced by `/work`; nothing else was written by hand.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const AMP: &str = "amp";
const THREAD: &str = "T-0f3a2b1c-4d5e-6f70-8192-a3b4c5d6e7f8";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(AMP)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(AMP).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

#[test]
fn every_hook_is_read_at_its_moment() {
    for (name, moment) in [
        ("session-start", Moment::SessionStart),
        ("prompt", Moment::Prompt),
        ("before-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("after-mcp-write", Moment::AfterTool),
        ("turn-end", Moment::TurnEnd),
        ("setup", Moment::Other),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

#[test]
fn the_session_is_amp_s_thread_and_its_directory_the_workspace() {
    for name in [
        "session-start",
        "prompt",
        "before-read",
        "after-create",
        "turn-end",
    ] {
        let event = event(name);
        assert_eq!(event.session_id, THREAD, "{name}");
        assert_eq!(event.cwd, "/work", "{name}");
    }
    assert_eq!(event("setup").session_id, "");
    assert_eq!(event("prompt").prompt.as_deref(), Some("write, edit, read"));
}

/// A call is read for what Amp's helpers say it does: the shell command of `shell_command` and `Bash`,
/// the files `create_file`, `edit_file` and `apply_patch` change; `Read` names its path.
#[test]
fn each_call_is_read_for_what_amp_s_helpers_say_it_does() {
    let shell = ToolKind::Shell {
        command: "echo probe > probe.txt".to_owned(),
    };
    for name in ["before-shell", "after-shell", "after-bash"] {
        assert_eq!(kind(name), shell, "{name}");
    }
    for (name, path) in [
        ("after-create", "/work/new.md"),
        ("after-edit", "/work/notes.md"),
        ("after-patch", "/work/notes.md"),
    ] {
        assert_eq!(
            kind(name),
            ToolKind::Writes {
                paths: vec![path.to_owned()]
            },
            "{name}"
        );
    }
    let probe = ToolKind::Reads {
        path: "/work/probe.txt".to_owned(),
    };
    assert_eq!(kind("before-read"), probe);
    assert_eq!(kind("after-read"), probe);
}

#[test]
fn the_tool_s_answer_is_what_the_model_is_handed() {
    assert_eq!(event("after-shell").tool.unwrap().result, "probe\n");
    let council = event("after-mcp-write").tool.unwrap();
    assert_eq!(council.name, "mcp__ai-council__update_knowledge");
    assert!(
        council.result.contains("<knowledge_updated fqn="),
        "{}",
        council.result
    );
}

/// `agent.start` takes a message appended to the person's prompt; `agent.end` continues the thread
/// with a user message — the forms Amp's plugin types name.
#[test]
fn text_rides_the_prompt_and_a_hold_continues_the_thread() {
    let (_, dialect) = adapters::for_agent(AMP).unwrap();
    let text = dialect
        .render("agent.start", &Reply::text("replaced: x.sh"))
        .expect("agent.start");
    let answer: serde_json::Value = serde_json::from_str(&text).unwrap();
    assert_eq!(
        answer,
        serde_json::json!({"message": {"content": "replaced: x.sh", "display": false}})
    );
    let held = dialect
        .render("agent.end", &Reply::hold("the checklist"))
        .expect("agent.end");
    let answer: serde_json::Value = serde_json::from_str(&held).unwrap();
    assert_eq!(answer["action"], "continue");
    let message = answer["userMessage"].as_str().unwrap();
    assert!(message.ends_with("the checklist"), "{message}");
    assert_eq!(
        dialect.render("agent.end", &Reply::default()),
        Some(String::new())
    );
    for name in ["tool.call", "tool.result", "session.start", "plugin.setup"] {
        assert_eq!(dialect.render(name, &Reply::text("x")), None, "{name}");
    }
}

/// The turn a hold started opens with the hold's own message, so the end of that turn is not held
/// again.
#[test]
fn the_turn_a_hold_started_is_not_held_again() {
    assert!(!event("turn-end").held_before);
    assert!(event("turn-end-held").held_before);
    // The message a hold continues the thread with is the one the next turn's end opens with.
    let (_, dialect) = adapters::for_agent(AMP).unwrap();
    let held = dialect
        .render("agent.end", &Reply::hold("the checklist"))
        .unwrap();
    let message = serde_json::from_str::<serde_json::Value>(&held).unwrap()["userMessage"].clone();
    let mut next: serde_json::Value = serde_json::from_str(&payload("turn-end")).unwrap();
    next["event"]["message"] = message;
    match dialect.read(&next.to_string()) {
        Inbound::Event(event) => assert!(event.held_before, "the turn a hold started"),
        other => panic!("{other:?}"),
    }
}

#[test]
fn amp_s_hooks_are_named_not_checked_live() {
    let said = adapters::unverified(AMP).expect("Amp's hooks are not checked live");
    assert!(said.contains("Amp"), "{said}");
}

#[test]
fn a_payload_that_is_not_the_plugin_s_is_still_read_without_a_panic() {
    let (_, dialect) = adapters::for_agent(AMP).unwrap();
    assert!(matches!(dialect.read(""), Inbound::Empty));
    match dialect.read("not json") {
        Inbound::Event(event) => assert_eq!(event.moment, Moment::Other),
        other => panic!("{other:?}"),
    }
}
