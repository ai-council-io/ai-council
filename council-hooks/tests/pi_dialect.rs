//! The `pi` dialect, on payloads Council's own extension (`scripts/hooks/ai-council-conventions/
//! pi_extension/ai-council.js`) handed a recording program from inside pi 1.6.0 and oh-my-pi 19.1.0
//! (HK-6.6, 2026-11-23): both release builds in a sandbox HOME, on a fake OpenAI chat model, one turn
//! that called `bash`, `write`, `edit` and `read`. The session's directory in them is replaced by
//! `/work`; nothing else was written by hand.
//!
//! Every expectation is a fact of the recording: one extension and one dialect for both agents, the
//! end of a turn is `agent_before_settle` in pi and `session_stop` in oh-my-pi, `ctx.cwd` is the
//! session's directory so a relative path is made absolute against it, and oh-my-pi fills `path` and
//! `paths` into its `edit` input itself.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const AGENTS: [&str; 2] = ["pi", "oh-my-pi"];

fn payload(agent: &str, name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(agent)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(agent: &str, name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(agent).unwrap();
    match dialect.read(&payload(agent, name)) {
        Inbound::Event(event) => event,
        other => panic!("{agent} {name}: not an event: {other:?}"),
    }
}

fn kind(agent: &str, name: &str) -> ToolKind {
    event(agent, name)
        .tool
        .expect("a tool event names its tool")
        .kind
}

#[test]
fn every_recorded_event_is_read_at_its_moment_in_both_agents() {
    for agent in AGENTS {
        for (name, moment) in [
            ("session-start", Moment::SessionStart),
            ("prompt", Moment::Prompt),
            ("before-shell", Moment::BeforeTool),
            ("after-shell", Moment::AfterTool),
            ("turn-end", Moment::TurnEnd),
            ("session-end", Moment::SessionEnd),
        ] {
            assert_eq!(event(agent, name).moment, moment, "{agent} {name}");
        }
    }
}

#[test]
fn the_end_of_a_turn_is_each_agent_s_own_event() {
    assert_eq!(event("pi", "turn-end").name, "agent_before_settle");
    assert_eq!(event("oh-my-pi", "turn-end").name, "session_stop");
}

#[test]
fn the_session_is_the_one_the_extension_read_from_the_agent() {
    assert_eq!(
        event("pi", "prompt").session_id,
        "01a20534-ed37-74cf-8376-404fa78fc84e"
    );
    assert_eq!(
        event("oh-my-pi", "before-read").session_id,
        "01a20537-7f5f-73e4-94cd-7d7eea01e674"
    );
}

/// `ctx.cwd` is where the session works, so a relative path is read from it.
#[test]
fn each_tool_is_read_for_what_it_does_and_its_path_from_the_session_s_directory() {
    for agent in AGENTS {
        assert_eq!(
            kind(agent, "before-shell"),
            ToolKind::Shell {
                command: "echo probe > probe.txt".to_owned()
            },
            "{agent}"
        );
        let notes = ToolKind::Writes {
            paths: vec!["/work/notes.md".to_owned()],
        };
        assert_eq!(kind(agent, "before-write"), notes, "{agent}");
        assert_eq!(kind(agent, "before-edit"), notes, "{agent}");
    }
    assert_eq!(
        kind("pi", "before-read"),
        ToolKind::Reads {
            path: "/work/probe.txt".to_owned()
        }
    );
    assert_eq!(
        kind("oh-my-pi", "before-read"),
        ToolKind::Reads {
            path: "/work/notes.md".to_owned()
        }
    );
}

/// Measured on both: the message `before_agent_start` returns reaches the model once a turn; a
/// tool result's `additionalContext` reaches it in oh-my-pi only, so the answer goes on the prompt.
#[test]
fn only_the_prompt_event_carries_text_to_the_model() {
    for agent in AGENTS {
        let (_, dialect) = adapters::for_agent(agent).unwrap();
        let reply = Reply::text("replaced: x.sh".to_owned());
        let out = dialect
            .render("before_agent_start", &reply)
            .expect("before_agent_start");
        let answer: serde_json::Value = serde_json::from_str(&out).unwrap();
        assert_eq!(
            answer,
            serde_json::json!({"message": {"customType": "ai-council", "content": "replaced: x.sh", "display": false}}),
            "{agent}"
        );
        for name in [
            "session_start",
            "tool_call",
            "tool_result",
            "agent_before_settle",
            "session_stop",
            "session_shutdown",
        ] {
            assert_eq!(dialect.render(name, &reply), None, "{agent} {name}");
        }
    }
}

#[test]
fn a_payload_that_is_not_the_extension_s_is_still_read_without_a_panic() {
    let (_, dialect) = adapters::for_agent("pi").unwrap();
    assert!(matches!(dialect.read(""), Inbound::Empty));
    match dialect.read("not json") {
        Inbound::Event(event) => assert_eq!(event.moment, Moment::Other),
        other => panic!("{other:?}"),
    }
}

/// A patch over two files names no `path`: oh-my-pi gives only `paths`, and every file is a write.
#[test]
fn an_oh_my_pi_edit_over_two_files_writes_both() {
    assert_eq!(
        kind("oh-my-pi", "before-edit-two-files"),
        ToolKind::Writes {
            paths: vec!["/work/notes.md".to_owned(), "/work/other.md".to_owned()],
        }
    );
}
