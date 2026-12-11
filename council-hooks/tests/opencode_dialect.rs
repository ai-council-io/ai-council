//! The `opencode` dialect, on payloads Council's own plugin (`scripts/hooks/ai-council-conventions/
//! opencode_plugin/ai-council.js`) handed a recording program from inside opencode V2 2.3.2 (HK-6.7,
//! 2026-11-23): the release build in a sandbox HOME, on a fake OpenAI chat model, one turn that called
//! `shell`, `write`, `edit` and `read`. The session's directory in them is replaced by `/work`;
//! nothing else was written by hand.
//!
//! Every expectation is a fact of the recording: the gate is `permission.evaluate`, which names the
//! action (`shell`, `edit` for a write too, `read`) and its resources; the tool hooks name the tool
//! and its input; the plugin's directory (`ctx.location.directory`) is the session's, so a relative
//! path is made absolute against it; `session.context` runs before every model call and is where text
//! reaches the model.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};

const OPENCODE: &str = "opencode";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(OPENCODE)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(OPENCODE).unwrap();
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
        ("permission-shell", Moment::BeforeTool),
        ("after-shell", Moment::AfterTool),
        ("context", Moment::Other),
        ("before-shell", Moment::Other),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

#[test]
fn the_session_is_opencode_s_own_id() {
    assert_eq!(event("prompt").session_id, "ses_dfa737811ffeJN1cVkLhPgOUFc");
    assert_eq!(
        event("permission-read").session_id,
        "ses_dfa737811ffeJN1cVkLhPgOUFc"
    );
}

/// The gate names the action and its resources; the tool hooks name the tool and its input. Both are
/// read for what the call does, with a path made absolute from the session's directory.
#[test]
fn the_gate_and_the_tool_hooks_read_each_call_for_what_it_does() {
    let shell = ToolKind::Shell {
        command: "echo probe > probe.txt".to_owned(),
    };
    assert_eq!(kind("permission-shell"), shell);
    assert_eq!(kind("after-shell"), shell);
    let notes = ToolKind::Writes {
        paths: vec!["/work/notes.md".to_owned()],
    };
    for name in [
        "permission-write",
        "permission-edit",
        "after-write",
        "after-edit",
    ] {
        assert_eq!(kind(name), notes, "{name}");
    }
    let probe = ToolKind::Reads {
        path: "/work/probe.txt".to_owned(),
    };
    assert_eq!(kind("permission-read"), probe);
    assert_eq!(kind("after-read"), probe);
}

/// Measured on 2.3.2: text the plugin appends to `system` in `session.context` reaches the model on
/// every call; the prompt hook has no channel for text.
#[test]
fn only_the_model_request_carries_text_to_the_model() {
    let (_, dialect) = adapters::for_agent(OPENCODE).unwrap();
    let reply = Reply::text("replaced: x.sh".to_owned());
    let out = dialect
        .render("session.context", &reply)
        .expect("session.context");
    let answer: serde_json::Value = serde_json::from_str(&out).unwrap();
    assert_eq!(
        answer,
        serde_json::json!({"system": [{"type": "text", "text": "replaced: x.sh"}]})
    );
    for name in [
        "session.prompt",
        "permission.evaluate",
        "tool.execute.before",
        "tool.execute.after",
    ] {
        assert_eq!(dialect.render(name, &reply), None, "{name}");
    }
}

#[test]
fn a_payload_that_is_not_the_plugin_s_is_still_read_without_a_panic() {
    let (_, dialect) = adapters::for_agent(OPENCODE).unwrap();
    assert!(matches!(dialect.read(""), Inbound::Empty));
    match dialect.read("not json") {
        Inbound::Event(event) => assert_eq!(event.moment, Moment::Other),
        other => panic!("{other:?}"),
    }
}
