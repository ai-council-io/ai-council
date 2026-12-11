//! Cursor's dialect, on payloads WRITTEN FROM CURSOR'S DOCUMENTATION (cursor.com/docs/hooks, read
//! 2026-11-25), not recorded: no Cursor session could run a hook — it runs none before its sign-in,
//! and there is no account (HK-6.5, HK-D14). `tests/payloads/cursor/README.md` says what the
//! documentation leaves open. Every expectation here is a statement of that documentation, so a
//! green run says the adapter reads the documented payload, not that Cursor sends it.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const CURSOR: &str = "cursor";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(CURSOR)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(CURSOR).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn render(event_name: &str, reply: &Reply) -> Option<String> {
    let (_, dialect) = adapters::for_agent(CURSOR).unwrap();
    dialect.render(event_name, reply)
}

#[test]
fn every_documented_event_is_read_at_its_moment() {
    for (name, moment) in [
        ("session-start", Moment::SessionStart),
        ("prompt", Moment::Prompt),
        ("before-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("after-file-edit", Moment::AfterTool),
        ("after-mcp-write", Moment::AfterTool),
        ("stop-completed", Moment::TurnEnd),
        ("session-end", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// A stop that did not complete (aborted, error) is not the end of a turn a hook should act on.
#[test]
fn a_stop_that_did_not_complete_is_not_the_end_of_a_turn() {
    assert_ne!(event("stop-aborted").moment, Moment::TurnEnd);
}

/// The session is `conversation_id` in every event — `session_id` comes with the session's start and
/// end only, so keying state by it would leave the tool events without a session.
#[test]
fn the_session_is_the_conversation_and_the_turn_the_generation() {
    for name in [
        "session-start",
        "prompt",
        "after-shell",
        "after-file-edit",
        "session-end",
    ] {
        let read = event(name);
        assert_eq!(read.session_id, "c-1f0d7e3a", "{name}");
        assert_eq!(read.turn_id, "g-5b2c9e11", "{name}");
    }
}

/// `cwd` comes with the tool events only; elsewhere the session's directory is the workspace root.
#[test]
fn the_directory_is_cwd_or_else_the_first_workspace_root() {
    assert_eq!(event("after-shell").cwd, "/work");
    for name in [
        "session-start",
        "prompt",
        "stop-completed",
        "after-mcp-write",
    ] {
        assert_eq!(event(name).cwd, "/work", "{name}");
    }
}

#[test]
fn the_prompt_is_read_on_the_prompt_event_only() {
    assert_eq!(event("prompt").prompt.as_deref(), Some("add a probe file"));
    assert_eq!(event("session-start").prompt, None);
}

#[test]
fn a_shell_call_is_read_with_its_command_and_answer() {
    let tool = event("after-shell").tool.unwrap();
    assert_eq!(
        tool.kind,
        ToolKind::Shell {
            command: "echo hi > out.txt".to_owned()
        }
    );
    assert!(tool.result.contains("exitCode"), "{}", tool.result);
}

/// An edit is `afterFileEdit` with its absolute path; nothing else is read as a write, so no edit
/// is counted twice (the `postToolUse` of an edit shows no documented input).
#[test]
fn a_file_edit_is_a_write_of_its_file_and_a_read_names_its_file() {
    assert_eq!(
        event("after-file-edit").tool.unwrap().kind,
        ToolKind::Writes {
            paths: vec!["/work/probe.py".to_owned()]
        }
    );
    assert_eq!(
        event("before-read-file").tool.unwrap().kind,
        ToolKind::Reads {
            path: "/work/probe.py".to_owned()
        }
    );
    let mcp_after_tool = event("after-mcp-call").tool.unwrap();
    assert_eq!(mcp_after_tool.kind, ToolKind::Other);
}

/// The MCP call's server and tool make one name `council_tools::bare` reads, the arguments and the
/// answer come out of their JSON text — and another server's tool of the same shape is not Council's.
#[test]
fn an_mcp_call_names_council_s_tool_with_its_arguments_and_answer() {
    let tool = event("after-mcp-write").tool.unwrap();
    assert_eq!(
        council_hooks::council_tools::bare(&tool.name),
        Some("store_knowledge")
    );
    assert_eq!(tool.input["cited_files"][0], "probe.py");
    assert!(
        tool.result.contains("knowledge/note/abc"),
        "{}",
        tool.result
    );
    let other = event("after-other-mcp").tool.unwrap();
    assert_eq!(council_hooks::council_tools::bare(&other.name), None);
}

/// `postToolUse` is the one awaited event whose text reaches the conversation; elsewhere a hook
/// keeps what it had to say.
#[test]
fn text_for_the_model_goes_out_on_a_tool_s_end_only() {
    let reply = Reply::text("notice");
    let out = render("postToolUse", &reply).unwrap();
    let doc: serde_json::Value = serde_json::from_str(out.trim()).unwrap();
    assert_eq!(doc["additional_context"], "notice");
    assert_eq!(
        render("postToolUse", &Reply::default()).as_deref(),
        Some("")
    );
    for name in [
        "sessionStart",
        "beforeSubmitPrompt",
        "preToolUse",
        "afterFileEdit",
        "stop",
        "",
    ] {
        assert_eq!(render(name, &reply), None, "{name}");
    }
}

/// A payload the adapter does not know is an event of no moment, so no hook acts on it (HK-D14).
#[test]
fn a_payload_it_does_not_know_moves_no_hook() {
    let (_, dialect) = adapters::for_agent(CURSOR).unwrap();
    let Inbound::Event(read) = dialect.read(r#"{"hook_event_name":"somethingNew"}"#) else {
        panic!("not an event");
    };
    assert_eq!(read.moment, Moment::Other);
    assert!(read.tool.is_none());
}

/// What is not checked live is said beside what the agent lacks (HK-D14, invariant 11).
#[test]
fn the_hooks_level_says_it_was_not_checked_live() {
    let said = adapters::unverified(CURSOR).expect("Cursor's hooks are not checked live");
    assert!(said.contains("documentation"), "{said}");
    assert_eq!(adapters::unverified("grok-build"), None);
}
