//! The `kilo` dialect, on payloads Council's own plugin (`scripts/hooks/ai-council-conventions/
//! kilo_plugin/ai-council.js`) handed a recording program from inside Kilo Code CLI 7.8.40 (HK-7.35
//! part 11, 2026-12-02): the npm build in a sandbox HOME, on a fake OpenAI chat model, one turn that
//! called `bash`, `write`, `edit` and `read`, and one that called an MCP server registered as
//! `ai-council` (a stand-in answering like Council's `update_knowledge`). The session's directory in
//! them is replaced by `/work`; nothing else was written by hand.
//!
//! Every expectation is a fact of the recording: the plugin's directory (`ctx.directory`) is the
//! session's, so a relative path is made absolute against it; a built-in tool's answer is a string,
//! an MCP tool's the content list; a part appended in `chat.message` reaches the model and stays in
//! the history; `session.idle` comes after the turn ended, with nothing to hold it.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const KILO: &str = "kilo-code";
const SESSION: &str = "ses_dc84391f9ffer7AHDpPWnS3VuS";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(KILO)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(KILO).unwrap();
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
        ("session-created", Moment::SessionStart),
        ("prompt", Moment::Prompt),
        ("before-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("after-mcp-write", Moment::AfterTool),
        ("idle", Moment::TurnEnd),
        ("system", Moment::Other),
        ("setup", Moment::Other),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

#[test]
fn the_session_is_kilo_s_own_id_and_its_directory_the_plugin_s() {
    for name in [
        "session-created",
        "prompt",
        "before-read",
        "after-write",
        "idle",
    ] {
        let event = event(name);
        assert_eq!(event.session_id, SESSION, "{name}");
        assert_eq!(event.cwd, "/work", "{name}");
    }
    assert_eq!(event("setup").session_id, "");
}

#[test]
fn the_prompt_is_the_text_of_the_person_s_parts() {
    assert_eq!(
        event("prompt").prompt.as_deref(),
        Some("\"write, edit, read\"")
    );
}

/// Each call is read for what it does, a relative path made absolute from the session's directory;
/// `write` and `edit` name `filePath`, `bash` its command.
#[test]
fn each_tool_hook_reads_the_call_for_what_it_does() {
    let shell = ToolKind::Shell {
        command: "echo probe > probe.txt".to_owned(),
    };
    assert_eq!(kind("before-shell"), shell);
    assert_eq!(kind("after-shell"), shell);
    for (name, path) in [
        ("before-write", "/work/new.md"),
        ("after-write", "/work/new.md"),
        ("before-edit", "/work/notes.md"),
        ("after-edit", "/work/notes.md"),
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

/// The answer the model is handed: a built-in tool's string, an MCP tool's content list — where
/// Council's answer to a write is, for the hooks that read it.
#[test]
fn the_tool_s_answer_is_what_the_model_was_handed() {
    let shell = event("after-shell").tool.unwrap();
    assert_eq!(shell.result, "(no output)");
    let council = event("after-mcp-write").tool.unwrap();
    assert_eq!(council.name, "ai-council_update_knowledge");
    assert!(
        council.result.contains("<knowledge_updated fqn="),
        "{}",
        council.result
    );
    assert_eq!(
        council.input["fqn"],
        "a1000000-0000-4000-8000-000000000001::knowledge/note/0138bab0387e4b1b99697c017e6ae1a4"
    );
}

/// Measured on 7.8.40: a part appended to the person's message in `chat.message` reaches the model
/// and stays in the history; no other hook the plugin registers carries text.
#[test]
fn only_the_person_s_message_carries_text_to_the_model() {
    let (_, dialect) = adapters::for_agent(KILO).unwrap();
    let reply = Reply::text("replaced: x.sh".to_owned());
    let out = dialect
        .render("chat.message", &reply)
        .expect("chat.message");
    let answer: serde_json::Value = serde_json::from_str(&out).unwrap();
    assert_eq!(
        answer,
        serde_json::json!({"parts": [{"type": "text", "text": "replaced: x.sh"}]})
    );
    assert_eq!(
        dialect.render("chat.message", &Reply::default()),
        Some(String::new())
    );
    for name in [
        "experimental.chat.system.transform",
        "tool.execute.before",
        "tool.execute.after",
        "session.created",
        "session.idle",
        "plugin.setup",
    ] {
        assert_eq!(dialect.render(name, &reply), None, "{name}");
    }
}

/// `session.idle` is published after the turn ended: a hold has nowhere to go.
#[test]
fn the_end_of_a_turn_is_not_held() {
    let (_, dialect) = adapters::for_agent(KILO).unwrap();
    assert_eq!(
        dialect.render("session.idle", &Reply::hold("checklist")),
        None
    );
    assert!(adapters::lacks(KILO)
        .iter()
        .any(|(hook, _, _)| *hook == "completion-check"));
}

#[test]
fn a_payload_that_is_not_the_plugin_s_is_still_read_without_a_panic() {
    let (_, dialect) = adapters::for_agent(KILO).unwrap();
    assert!(matches!(dialect.read(""), Inbound::Empty));
    match dialect.read("not json") {
        Inbound::Event(event) => assert_eq!(event.moment, Moment::Other),
        other => panic!("{other:?}"),
    }
}
