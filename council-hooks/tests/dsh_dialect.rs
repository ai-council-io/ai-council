//! DeepSeek Harness's dialect, on payloads Council's own plugin handed a recording program inside
//! `@deepseek-ai/dsh` 0.2.2-rc.5 (HK-6.8, 2026-12-01): the npm build in a sandbox, `--profile
//! headless`, a stand-in Anthropic Messages model, one turn that called `bash`, `write`, `read` and
//! `edit`. The sandbox's directory in them is replaced by `/work`; nothing else was written by hand.
//!
//! Every expectation here is a fact of the recording or of the measurement beside it: the session
//! opens with `agent/created`, `agent/pre-step` runs before every model request and brings the
//! person's message only on the first, tools name a path relative to the session's directory, and a
//! hook's text reaches the model from the step and after a tool's answer only.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const DSH: &str = "deepseek-harness";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(DSH)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(DSH).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> Option<String> {
    let (_, dialect) = adapters::for_agent(DSH).unwrap();
    dialect.render(event_name, reply)
}

#[test]
fn every_recorded_event_is_read_at_its_moment() {
    for (name, moment) in [
        ("created", Moment::SessionStart),
        ("prompt", Moment::Prompt),
        ("step", Moment::Continuation),
        ("before-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("turn-stopping", Moment::TurnEnd),
        ("disposed", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// Only the step that brings the person's message is a prompt, and only it carries their words: a
/// step that continues the turn is no new prompt, so telemetry does not count one per model request.
#[test]
fn the_person_s_words_are_read_on_the_prompt_and_nowhere_else() {
    let prompt = event("prompt");
    assert_eq!(prompt.prompt.as_deref(), Some("do the steps"));
    assert_eq!(
        prompt.session_id,
        "session-7ffe1b7f-e7be-491d-85e8-bdab8fd2db30"
    );
    assert_eq!(prompt.cwd, "/work");
    assert_eq!(prompt.turn_id, "");
    assert_eq!(event("step").prompt, None);
    assert_eq!(event("before-read").reader.call_id, "toolu_2");
}

#[test]
fn each_tool_dsh_called_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-shell"),
        ToolKind::Shell {
            command: "echo probe > a.txt".to_owned()
        }
    );
    let written = ToolKind::Writes {
        paths: vec!["/work/b.txt".to_owned()],
    };
    assert_eq!(kind("before-write"), written);
    assert_eq!(kind("after-edit"), written);
    assert_eq!(
        kind("before-read"),
        ToolKind::Reads {
            path: "/work/b.txt".to_owned()
        }
    );
}

#[test]
fn a_tool_s_answer_is_read_after_it_and_not_before() {
    let after = event("after-read").tool.unwrap();
    assert!(after.result.contains("1: one"), "{}", after.result);
    assert_eq!(event("before-read").tool.unwrap().result, "");
}

/// Text goes where it reaches the model — the step and after a tool's answer; elsewhere there is no
/// channel, and a hook that keeps its text for a channel (the update notice) keeps it.
#[test]
fn text_is_rendered_only_where_it_reaches_the_model() {
    let reply = Reply::text("hello");
    for event_name in ["agent/pre-step", "tools/post-execute"] {
        let out = rendered(event_name, &reply).expect("a channel");
        let answer: serde_json::Value = serde_json::from_str(&out).unwrap();
        assert_eq!(
            answer,
            serde_json::json!({"context": "hello"}),
            "{event_name}"
        );
        assert_eq!(rendered(event_name, &Reply::default()).as_deref(), Some(""));
    }
    for event_name in [
        "agent/created",
        "tools/pre-execute",
        "agent/turn-stopping",
        "agent/disposed",
    ] {
        assert_eq!(rendered(event_name, &reply), None, "{event_name}");
    }
}

#[test]
fn what_dsh_cannot_run_is_named_with_why() {
    let lacks = adapters::lacks(DSH);
    for hook in ["kb-gate", "context", "completion-check"] {
        let (_, _, why) = lacks
            .iter()
            .find(|(name, _, _)| *name == hook)
            .unwrap_or_else(|| panic!("{hook} not named"));
        assert!(!why.is_empty());
    }
}
