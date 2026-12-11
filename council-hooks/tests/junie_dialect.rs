//! Junie CLI read through the Claude dialect, on payloads Junie 26.11.4 (4231.2) itself handed a
//! recording hook (HK-7.35, part 9, 2026-12-02): the public build in a sandbox with `JUNIE_HOME` set,
//! no JetBrains sign-in, on a fake LiteLLM proxy, one turn that called `create`, `search_replace`,
//! `multi_edit`, an MCP tool, `bash` and `open`. What was changed by hand is in
//! `tests/payloads/junie/README.md`.
//!
//! Every expectation here is a fact of the recording or of the measurement beside it: Junie hands
//! Claude Code's field and tool names under Claude Code's event names, but its `cwd` is Junie's own
//! home and the session's project is `project_path`; Junie reads every form of answer Claude Code
//! does — plain stdout on the prompt, the labelled envelope before and after a call, a refusal in it,
//! `decision: block` on Stop — and reads no more than 65 536 bytes of a hook's stdout on any event.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::channel::Unit;
use council_hooks::event::{Event, Inbound, Moment, Reply, ToolKind};
use serde_json::{json, Value};

const JUNIE: &str = "junie";

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(JUNIE)
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn event(name: &str) -> Event {
    let (_, dialect) = adapters::for_agent(JUNIE).unwrap();
    match dialect.read(&payload(name)) {
        Inbound::Event(event) => event,
        other => panic!("{name}: not an event: {other:?}"),
    }
}

fn kind(name: &str) -> ToolKind {
    event(name).tool.expect("a tool event names its tool").kind
}

fn rendered(event_name: &str, reply: &Reply) -> String {
    let (_, dialect) = adapters::for_agent(JUNIE).unwrap();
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
        ("stop", Moment::TurnEnd),
        ("session-end", Moment::SessionEnd),
    ] {
        assert_eq!(event(name).moment, moment, "{name}");
    }
}

/// Recorded: Junie's `cwd` is its own home (`JUNIE_HOME`) on every event; the session's project is
/// `project_path`. Read by `cwd`, every hook would look for the project in Junie's home.
#[test]
fn the_session_s_directory_is_the_project_not_junie_s_home() {
    for name in [
        "session-start",
        "prompt",
        "before-bash",
        "stop",
        "session-end",
    ] {
        assert_eq!(event(name).cwd, "/work/project", "{name}");
    }
}

#[test]
fn the_session_the_prompt_and_the_call_are_read() {
    let prompt = event("prompt");
    assert_eq!(prompt.session_id, "session-261202-185502-qkhi");
    assert_eq!(prompt.prompt.as_deref(), Some("write smoke"));
    assert_eq!(
        prompt.reader.transcript, "",
        "Junie names no session record in its payload"
    );
    assert_eq!(event("after-bash").reader.call_id, "call_5");
}

#[test]
fn each_tool_junie_called_is_read_for_what_it_does() {
    assert_eq!(
        kind("before-bash"),
        ToolKind::Shell {
            command: "echo smoke-junie > smoke.txt".to_owned()
        }
    );
    assert_eq!(
        kind("before-read"),
        ToolKind::Reads {
            path: "/work/project/made.txt".to_owned()
        }
    );
    for name in ["before-write", "before-edit"] {
        assert!(
            matches!(kind(name), ToolKind::Writes { paths } if paths.len() == 1 && paths[0].starts_with("/work/project/")),
            "{name}"
        );
    }
    assert_eq!(
        kind("before-multi-edit"),
        ToolKind::Writes {
            paths: vec!["/work/project/edit.txt".to_owned()]
        },
        "multi_edit keeps its own name and writes its file_path"
    );
    assert_eq!(kind("before-mcp"), ToolKind::Other);
}

#[test]
fn a_finished_call_carries_its_answer_as_the_model_got_it() {
    let council = event("after-mcp").tool.unwrap();
    assert_eq!(council.name, "mcp_ai-council_list_projects");
    assert_eq!(council.result, "PROJECTS-ANSWER");
    assert!(event("after-read").tool.unwrap().result.contains("1:x"));
}

#[test]
fn the_turn_end_is_not_held_before() {
    assert!(!event("stop").held_before);
}

/// Measured: plain stdout on the prompt reaches the model (in `<additional_context>`).
#[test]
fn text_for_the_model_on_the_prompt_is_plain_stdout() {
    assert_eq!(rendered("UserPromptSubmit", &Reply::text("NOTE")), "NOTE\n");
}

/// Measured: before and after a call the envelope's `additionalContext` reaches the model, joined to
/// the call's answer.
#[test]
fn text_beside_a_call_rides_in_the_envelope() {
    for name in ["PreToolUse", "PostToolUse"] {
        let json = rendered_json(name, &Reply::text("NOTE"));
        assert_eq!(
            json["hookSpecificOutput"]["additionalContext"], "NOTE",
            "{name}"
        );
        assert_eq!(json["hookSpecificOutput"]["hookEventName"], name);
    }
}

/// Measured: the envelope's `permissionDecision: deny` refuses the call and its reason reaches the
/// model; a top-level `decision: block` before a call Junie 4231.2 does not read — the call ran.
#[test]
fn a_refused_call_carries_its_reason_in_the_envelope() {
    let reply = Reply {
        refusal: Some("ASK THE BASE".to_owned()),
        ..Reply::default()
    };
    let json = rendered_json("PreToolUse", &reply);
    assert_eq!(json["hookSpecificOutput"]["permissionDecision"], "deny");
    assert_eq!(
        json["hookSpecificOutput"]["permissionDecisionReason"],
        "ASK THE BASE"
    );
    assert!(json.get("decision").is_none());
}

/// Measured: `decision: block` on Stop holds the turn; the reason comes back as a user message.
#[test]
fn a_held_turn_end_carries_its_reason() {
    assert_eq!(
        rendered_json("Stop", &Reply::hold("CHECKLIST")),
        json!({"decision": "block", "reason": "CHECKLIST"})
    );
}

/// Measured: a `systemMessage` at the session's start reaches the person ("Session start hook: …").
#[test]
fn a_line_for_the_person_at_the_session_s_start_is_a_system_message() {
    let reply = Reply {
        said: Some("INSTALL".to_owned()),
        ..Reply::default()
    };
    assert_eq!(
        rendered_json("SessionStart", &reply),
        json!({"systemMessage": "INSTALL"})
    );
}

/// Measured: Junie reads at most 65 536 bytes of a hook's stdout, the JSON around the text included
/// (ASCII and Cyrillic, on the prompt, after a call and on Stop); the channel leaves room for it.
#[test]
fn the_channel_is_bytes_under_junie_s_cut_of_a_hook_s_stdout() {
    let (_, dialect) = adapters::for_agent(JUNIE).unwrap();
    let channels = dialect.channels().expect("Junie's channels are measured");
    for channel in [Some(channels.beside), channels.hold] {
        let channel = channel.expect("the text beside a call and a held turn's reason are bounded");
        assert_eq!(channel.unit, Unit::Bytes);
        assert!(
            channel.limit < 65_536 && channel.limit >= 50_000,
            "{channel:?}"
        );
    }
    assert_eq!(channels.wide, None, "a refusal rides in the same stdout");
}

/// What the program cannot do in Junie is said, each gap with its kind (HK invariant 11). The KB-first
/// gate, its marker and recall work since HK-7.41: Junie's own state at
/// `$JUNIE_HOME/sessions/<session_id>/state.json` is read by the form of `junie_record`. Handing the
/// rulebook over through a refusal is not registered: a refusal is no wider than the text beside a
/// call (measured 2026-12-10).
#[test]
fn what_junie_lacks_is_named() {
    let lacked: Vec<&str> = adapters::lacks(JUNIE)
        .iter()
        .map(|(hook, _, _)| *hook)
        .collect();
    for hook in ["kb-gate:waiver", "deliver-to-agent"] {
        assert!(lacked.contains(&hook), "{hook}: {lacked:?}");
    }
    for hook in [
        "context",
        "install-status",
        "completion-check",
        "kb-gate",
        "kb-marker",
        "recall-trigger",
    ] {
        assert!(!lacked.contains(&hook), "{hook} works in Junie: {lacked:?}");
    }
}

/// Junie runs only its own hooks (`$JUNIE_HOME/config.json`), so nothing in its payload makes the
/// hook step aside; under Claude Code's registration the same payload is not Junie's either.
#[test]
fn junie_s_payload_is_junie_s_own() {
    let (_, dialect) = adapters::for_agent(JUNIE).unwrap();
    assert!(matches!(
        dialect.read(&payload("prompt")),
        Inbound::Event(_)
    ));
}
