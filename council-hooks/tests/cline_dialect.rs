//! Cline's dialect, on payloads Cline CLI 3.0.76 itself handed a recording hook (HK-7.35 part 13,
//! 2026-12-03): the public build in a sandbox HOME on a fake OpenAI-compatible model,
//! `cline --json -y "<prompt>"`, one run that called Council's MCP tool, `run_commands`, `editor`,
//! `read_files` and `submit_and_exit`. The sandbox's directory in them is replaced by `/work` and the
//! person's login by `person`; nothing else was written by hand.
//!
//! Every expectation here is a fact of the recording or of the measurement beside it: a hook file per
//! event, Cline's own event names (`agent_start`, `prompt_submit`, `tool_call`, `tool_result`,
//! `agent_end`), the session in `sessionContext.rootSessionId`, the directory in `workspaceRoots`, and a
//! hook's text reaching the model only from the tool events, as `contextModification`.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const CLINE: &str = "cline";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(CLINE)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(CLINE).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> Option<String> {
    let (_, dialect) = adapters::for_agent(CLINE).unwrap();
    dialect.render(event_name, reply)
}

#[test]
fn every_recorded_event_is_read_at_its_moment() {
    for (name, moment) in [
        ("session-start", Moment::SessionStart),
        ("prompt", Moment::Prompt),
        ("before-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("turn-end", Moment::TurnEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// The session is the root session Cline names in every payload — not the conversation (`taskId`),
/// which a sub-agent's hooks would name differently — and the directory is the workspace's root.
#[test]
fn the_session_and_its_directory_are_read() {
    for name in ["session-start", "before-shell", "turn-end"] {
        let event = event(name);
        assert_eq!(event.session_id, "1796295674594_zmuvi", "{name}");
        assert_eq!(event.cwd, "/work", "{name}");
    }
    assert_eq!(event("before-shell").reader.call_id, "call_1");
}

#[test]
fn each_tool_cline_called_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-shell"),
        ToolKind::Shell {
            command: "echo probe-shell".to_owned()
        }
    );
    assert_eq!(
        kind("before-edit"),
        ToolKind::Writes {
            paths: vec!["/tmp/made.txt".to_owned()]
        }
    );
    assert_eq!(
        kind("before-read"),
        ToolKind::Reads {
            path: "/tmp/made.txt".to_owned()
        }
    );
    let mcp = event("before-mcp").tool.unwrap();
    assert_eq!(mcp.name, "ai-council__list_projects");
    assert_eq!(mcp.kind, ToolKind::Other);
}

#[test]
fn a_finished_call_carries_its_answer() {
    assert!(event("after-shell")
        .tool
        .unwrap()
        .result
        .contains("probe-shell"));
    let mcp = event("after-mcp").tool.unwrap();
    assert!(mcp.result.contains("PROJECTS-FROM-STUB"), "{}", mcp.result);
}

/// The person's text as Cline hands it to `prompt_submit` (recorded: Cline's own completion reminder).
#[test]
fn the_prompt_text_is_read() {
    let prompt = event("prompt").prompt.unwrap_or_default();
    assert!(prompt.contains("submit_and_exit"), "{prompt}");
}

/// Measured: Cline reads `contextModification` from the tool events and hands it to the model as a
/// `<hook_context>` message that stays in the history; it runs every other event detached, with its
/// output ignored.
#[test]
fn text_reaches_the_model_from_the_tool_events_only() {
    let reply = Reply {
        context: "NOTE".to_owned(),
        ..Reply::default()
    };
    for name in ["tool_call", "tool_result", "PreToolUse", "PostToolUse"] {
        let out = rendered(name, &reply).expect("a tool event carries text");
        let json: serde_json::Value = serde_json::from_str(out.trim()).unwrap();
        assert_eq!(json["contextModification"], "NOTE", "{name}");
    }
    for name in [
        "agent_start",
        "prompt_submit",
        "agent_end",
        "session_shutdown",
    ] {
        assert_eq!(rendered(name, &reply), None, "{name}");
    }
    assert_eq!(
        rendered("tool_result", &Reply::default()),
        Some(String::new())
    );
}

/// Measured (by Cline's code, 3.0.76): `agent_end` runs detached and its answer is never read, so a
/// held end of a turn is never printed as if it worked.
#[test]
fn a_held_turn_end_is_not_rendered() {
    assert_eq!(
        rendered("agent_end", &Reply::hold("finish the checklist")),
        None
    );
}

/// The answers of several Council hooks on one event, as one answer Cline reads: the texts in order,
/// a blank line between them; nothing when no hook had anything to say.
#[test]
fn the_answers_of_one_event_s_hooks_are_one_answer() {
    let (_, dialect) = adapters::for_agent(CLINE).unwrap();
    let one = rendered("tool_result", &Reply::text("A")).unwrap();
    let two = rendered("tool_result", &Reply::text("B")).unwrap();
    let merged = dialect.merge(&[one, String::new(), two]);
    let json: serde_json::Value = serde_json::from_str(merged.trim()).unwrap();
    assert_eq!(json["contextModification"], "A\n\nB");
    assert_eq!(dialect.merge(&[String::new(), String::new()]), "");
}

/// The VS Code extension's hooks are documented with the event names and fields Cline's core still
/// sends beside its own (`hookName: "PreToolUse"`, `preToolUse.toolName`, `parameters` as strings),
/// and the extension's tool names; a payload in that form is read the same way. Not recorded: no
/// extension ran here (HK-7.35 part 13).
#[test]
fn the_extension_s_documented_payload_is_read() {
    let (_, dialect) = adapters::for_agent(CLINE).unwrap();
    let text = r#"{"hookName":"PreToolUse","taskId":"t1","workspaceRoots":["/work"],
        "preToolUse":{"toolName":"write_to_file","parameters":{"path":"src/a.py","content":"x"}}}"#;
    let Inbound::Event(event) = dialect.read(text) else {
        panic!("not an event")
    };
    assert_eq!(event.moment, Moment::BeforeTool);
    assert_eq!(event.session_id, "t1");
    assert_eq!(
        event.tool.unwrap().kind,
        ToolKind::Writes {
            paths: vec!["/work/src/a.py".to_owned()]
        }
    );
}
