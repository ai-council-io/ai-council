//! The `openclaw` dialect, on payloads Council's own plugin (`scripts/hooks/ai-council-conventions/
//! openclaw_plugin/index.js`) handed a recording program from inside OpenClaw 2026.12.1 (HK-7.35 part 12,
//! 2026-12-03): the npm build in a sandbox HOME, `openclaw agent --local` on a fake OpenAI chat model, one
//! turn that called `exec`, `read` and `write`, and one that called an MCP server registered as
//! `ai-council` (a stand-in answering like Council's `update_knowledge`) and `edit`. The workspace in them
//! is replaced by `/work`; nothing else was written by hand.
//!
//! Every expectation is a fact of the recording: the tools act in the agent's workspace, which OpenClaw
//! names to the turn hooks and the plugin keeps for the tool hooks; an MCP tool's hooks fire for
//! `dispatch_action` and again for the server's tool by its own name; `prependContext` from
//! `before_prompt_build` reaches the model; a revision asked for in `before_agent_finalize` is refused
//! after side effects.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const OPENCLAW: &str = "openclaw";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(OPENCLAW)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(OPENCLAW).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

#[test]
fn every_recorded_hook_is_read_at_its_moment() {
    for (name, moment) in [
        ("prompt", Moment::Prompt),
        ("before-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("after-mcp-write", Moment::AfterTool),
        ("finalize", Moment::TurnEnd),
        ("agent-end", Moment::Other),
        ("setup", Moment::Other),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// OpenClaw names the workspace to its turn hooks only; the tool hooks carry it because the plugin
/// kept it — the recording shows the same `/work` on both.
#[test]
fn the_session_is_openclaw_s_id_and_its_directory_the_workspace() {
    for (name, session) in [
        ("prompt", "fix1"),
        ("before-read", "fix1"),
        ("after-write", "fix1"),
        ("finalize", "fix1"),
        ("after-mcp-write", "fix3"),
    ] {
        let event = event(name);
        assert_eq!(event.session_id, session, "{name}");
        assert_eq!(event.cwd, "/work", "{name}");
    }
    assert_eq!(event("setup").session_id, "");
}

#[test]
fn the_prompt_is_the_person_s_text() {
    assert_eq!(
        event("prompt").prompt.as_deref(),
        Some("record the payloads")
    );
    assert_eq!(event("finalize").prompt, None);
}

/// Each call is read for what it does, a relative path made absolute from the workspace.
#[test]
fn each_tool_hook_reads_the_call_for_what_it_does() {
    let shell = ToolKind::Shell {
        command: "echo probe-shell > shell.txt && cat shell.txt".to_owned(),
    };
    assert_eq!(kind("before-shell"), shell);
    assert_eq!(kind("after-shell"), shell);
    let written = ToolKind::Writes {
        paths: vec!["/work/w.txt".to_owned()],
    };
    for name in ["before-write", "after-write", "before-edit", "after-edit"] {
        assert_eq!(kind(name), written, "{name}");
    }
    let read = ToolKind::Reads {
        path: "/work/shell.txt".to_owned(),
    };
    assert_eq!(kind("before-read"), read);
    assert_eq!(kind("after-read"), read);
}

/// The MCP tool's own hooks are the call; `dispatch_action`'s, around them, are a tool Council does
/// not know — read as the call too, Council's write would be counted twice.
#[test]
fn an_mcp_call_is_read_once_by_the_server_s_tool_name() {
    let council = event("after-mcp-write").tool.unwrap();
    assert_eq!(council.name, "ai-council__update_knowledge");
    assert_eq!(
        council.input["fqn"],
        "knowledge/note/0138bab0387e4b1b99697c017e6ae1a4"
    );
    assert!(
        council.result.contains("<knowledge_updated fqn="),
        "{}",
        council.result
    );
    for name in ["before-dispatch", "after-dispatch"] {
        let dispatch = event(name).tool.unwrap();
        assert_eq!(dispatch.name, "dispatch_action", "{name}");
        assert_eq!(dispatch.kind, ToolKind::Other, "{name}");
    }
}

#[test]
fn the_tool_s_answer_is_what_the_model_was_handed() {
    let shell = event("after-shell").tool.unwrap();
    assert!(shell.result.contains("probe-shell"), "{}", shell.result);
    assert_eq!(event("before-shell").tool.unwrap().result, "");
}

/// Measured on 2026.12.1: `prependContext` from `before_prompt_build` reaches the model for the whole
/// turn; no other hook the plugin registers carries text.
#[test]
fn only_the_prompt_carries_text_to_the_model() {
    let (_, dialect) = adapters::for_agent(OPENCLAW).unwrap();
    let reply = Reply::text("replaced: x.sh".to_owned());
    let out = dialect
        .render("before_prompt_build", &reply)
        .expect("before_prompt_build");
    let answer: serde_json::Value = serde_json::from_str(&out).unwrap();
    assert_eq!(
        answer,
        serde_json::json!({"prependContext": "replaced: x.sh"})
    );
    assert_eq!(
        dialect.render("before_prompt_build", &Reply::default()),
        Some(String::new())
    );
    for name in [
        "before_tool_call",
        "after_tool_call",
        "before_agent_finalize",
        "agent_end",
        "plugin.setup",
    ] {
        assert_eq!(dialect.render(name, &reply), None, "{name}");
    }
}

/// OpenClaw refuses a revision after side effects (measured), so the checklist is not registered and
/// nothing renders a hold.
#[test]
fn the_end_of_a_turn_is_not_held() {
    let (_, dialect) = adapters::for_agent(OPENCLAW).unwrap();
    assert_eq!(
        dialect.render("before_agent_finalize", &Reply::hold("checklist")),
        None
    );
    assert!(adapters::lacks(OPENCLAW)
        .iter()
        .any(|(hook, _, _)| *hook == "completion-check"));
}

#[test]
fn a_payload_that_is_not_the_plugin_s_is_still_read_without_a_panic() {
    let (_, dialect) = adapters::for_agent(OPENCLAW).unwrap();
    assert!(matches!(dialect.read(""), Inbound::Empty));
    match dialect.read("not json") {
        Inbound::Event(event) => assert_eq!(event.moment, Moment::Other),
        other => panic!("{other:?}"),
    }
}
