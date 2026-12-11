//! The Claude dialect read through each agent's profile, on payloads the agents themselves handed
//! a recording hook (`tests/payloads/<agent>/`): Codex 0.169.0 and Qwen Code 0.25.0 on fake models
//! (HK-7.7, 2026-11-18), Claude Code from the parity corpus the live hooks logged. Machine paths in
//! them are replaced by `/work`; nothing else was written by hand.
//!
//! Every expectation here is a fact of the recording: Codex names its shell `Bash` and its edits
//! `apply_patch` with the patch as `tool_input.command`; Qwen names its tools `run_shell_command`,
//! `write_file`, `edit`, `read_file` and runs UserPromptSubmit again, with an empty prompt, before
//! every model request that continues a turn.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::{Event, Inbound, Moment, ToolKind};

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
        other => panic!("{agent}/{name}: not an event: {other:?}"),
    }
}

fn kind(agent: &str, name: &str) -> ToolKind {
    event(agent, name)
        .tool
        .expect("a tool event names its tool")
        .kind
}

fn writes(paths: &[&str]) -> ToolKind {
    ToolKind::Writes {
        paths: paths.iter().map(|path| (*path).to_owned()).collect(),
    }
}

#[test]
fn a_shell_call_is_a_shell_call_whatever_the_agent_calls_it() {
    let shell = ToolKind::Shell {
        command: "echo probe-shell".to_owned(),
    };
    assert_eq!(kind("claude-code", "before-bash"), shell);
    assert_eq!(kind("codex", "before-shell"), shell);
    assert_eq!(kind("qwen-code", "before-shell"), shell);
}

#[test]
fn a_file_written_is_named_by_its_path_in_every_dialect_of_writing() {
    let probe = "/work/cwd/probe.txt";
    assert_eq!(kind("claude-code", "before-edit"), writes(&[probe]));
    assert_eq!(kind("claude-code", "before-write"), writes(&[probe]));
    assert_eq!(kind("qwen-code", "before-write-file"), writes(&[probe]));
    assert_eq!(kind("qwen-code", "before-edit"), writes(&[probe]));
}

/// Codex's patch names its files relative to the session's directory.
#[test]
fn a_codex_patch_names_the_files_it_touches_from_the_session_s_directory() {
    assert_eq!(
        kind("codex", "before-apply-patch"),
        writes(&["/work/cwd/probe.txt"])
    );
}

#[test]
fn a_file_read_is_named_by_its_path() {
    let read = ToolKind::Reads {
        path: "/work/cwd/probe.txt".to_owned(),
    };
    assert_eq!(kind("claude-code", "before-read"), read);
    assert_eq!(kind("qwen-code", "before-read-file"), read);
}

#[test]
fn each_agent_s_events_land_on_the_common_moments() {
    for agent in ["claude-code", "codex", "qwen-code"] {
        assert_eq!(event(agent, "session-start").moment, Moment::SessionStart);
        assert_eq!(event(agent, "prompt").moment, Moment::Prompt, "{agent}");
        assert_eq!(event(agent, "stop").moment, Moment::TurnEnd, "{agent}");
    }
    assert_eq!(event("codex", "before-shell").moment, Moment::BeforeTool);
    assert_eq!(event("codex", "after-shell").moment, Moment::AfterTool);
}

/// Qwen runs UserPromptSubmit before every model request of a turn; only the first carries what
/// the person typed. Read as prompts, the rest would repeat a prompt hook's text into the turn —
/// the recording shows the context of each one piling up in the next request.
#[test]
fn a_qwen_continuation_is_not_a_prompt() {
    assert_eq!(
        event("qwen-code", "prompt-continuation").moment,
        Moment::Continuation
    );
    assert_eq!(event("qwen-code", "prompt").moment, Moment::Prompt);
}

#[test]
fn a_turn_is_named_by_whichever_field_the_agent_keeps_it_in() {
    for (agent, field) in [
        ("claude-code", "prompt_id"),
        ("codex", "turn_id"),
        ("qwen-code", "prompt_id"),
    ] {
        let event = event(agent, "prompt");
        let recorded = event.payload[field].as_str().unwrap().to_owned();
        assert!(!recorded.is_empty(), "{agent}");
        assert_eq!(event.turn_id, recorded, "{agent}");
    }
}

#[test]
fn the_session_and_permission_mode_are_read_for_every_agent() {
    for (agent, name) in [
        ("claude-code", "before-bash"),
        ("codex", "before-shell"),
        ("qwen-code", "before-shell"),
    ] {
        let event = event(agent, name);
        assert!(!event.session_id.is_empty(), "{agent}");
        assert!(!event.permission_mode.is_empty(), "{agent}");
    }
}

/// An installer target that registers hooks for an agent the program cannot read would install a
/// hook that refuses on every call: every agent the registry installs hooks for has a profile.
#[test]
fn every_agent_the_registry_installs_hooks_for_is_read_by_the_program() {
    let table: serde_json::Value = serde_json::from_str(council_hooks::agents::TABLE).unwrap();
    for agent in table["agents"].as_array().unwrap() {
        let installs_hooks = agent["install"]["levels"]
            .as_array()
            .is_some_and(|levels| levels.iter().any(|level| level == "hooks"));
        if installs_hooks {
            let id = agent["id"].as_str().unwrap();
            assert!(
                adapters::for_agent(id).is_ok(),
                "{id}: {:?}",
                adapters::for_agent(id).err()
            );
        }
    }
}

#[test]
fn an_agent_the_program_cannot_read_is_refused_in_words() {
    let why = adapters::for_agent("no-such-agent")
        .err()
        .unwrap_or_default();
    assert!(why.contains("no agent"), "{why:?}");
}

/// The refusal of an agent of Claude Code's dialect whose payload nobody recorded is a guard, not a
/// state the registry may stay in: every such agent with supported hooks has its profile.
#[test]
fn every_agent_of_claude_code_s_dialect_is_read_by_a_profile() {
    for record in council_hooks::agents::AGENT_HOOKS
        .iter()
        .filter(|record| record.dialect == "claude" && record.status == "supported")
    {
        if let Err(why) = adapters::for_agent(record.id) {
            panic!("{}: {why}", record.id);
        }
    }
}

#[test]
fn the_reader_of_a_tool_call_is_named_from_the_recording() {
    let read = event("claude-code", "before-read").reader;
    assert_eq!(read.call_id, "toolu_01X7zkpR9rgTmADePLLpL5Zy");
    assert!(
        read.transcript
            .ends_with("530bf75a-1138-4144-b9f5-98a5b68c0100.jsonl"),
        "{}",
        read.transcript
    );
    assert_eq!(read.agent_id, "", "the main agent names no agent");
    assert_eq!(
        event("codex", "before-apply-patch").reader.call_id,
        "call_2"
    );
    // Qwen's own record names a call by the model's id (`tool_call_id`); its `tool_use_id` is
    // nowhere in it, so a refusal could never be witnessed by that one (tests/kb_gate_agents.rs).
    assert_eq!(
        event("qwen-code", "before-read-file").reader.call_id,
        "call_3"
    );
}

/// A refusal before a call (`deliver-to-agent`, `kb-gate`): Claude Code's dialect denies the call with
/// the reason the model reads, keeps the line the person sees, and keeps any text beside the call.
#[test]
fn a_refusal_before_a_call_is_a_deny_with_its_reason() {
    use council_hooks::event::Reply;
    let reply = Reply {
        context: String::new(),
        said: Some("AI Council: sent the rulebook".to_owned()),
        refusal: Some(
            "Read was not run yet — this session is receiving the rulebook first.".to_owned(),
        ),
        hold: None,
    };
    let out: serde_json::Value =
        serde_json::from_str(&adapters::claude::render("PreToolUse", &reply)).unwrap();
    assert_eq!(
        out,
        serde_json::json!({
            "systemMessage": "AI Council: sent the rulebook",
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "Read was not run yet — this session is receiving the rulebook first.",
            },
        })
    );
    let beside = Reply {
        context: "Rule A.".to_owned(),
        ..reply
    };
    let out: serde_json::Value =
        serde_json::from_str(&adapters::claude::render("PreToolUse", &beside)).unwrap();
    assert_eq!(out["hookSpecificOutput"]["additionalContext"], "Rule A.");
    assert_eq!(out["hookSpecificOutput"]["permissionDecision"], "deny");
}

/// Only the call about to run can be refused: after it, or on the prompt, a refusal is not a field
/// of the reply and nothing is printed for it alone.
#[test]
fn a_line_for_the_person_alone_is_said_on_a_tool_event_only() {
    use council_hooks::event::Reply;
    let reply = Reply::said(
        String::new(),
        "AI Council: the previous delivery did not reach the agent.",
    );
    let said: serde_json::Value =
        serde_json::from_str(&adapters::claude::render("PreToolUse", &reply)).unwrap();
    assert_eq!(
        said,
        serde_json::json!({"systemMessage": "AI Council: the previous delivery did not reach the agent."})
    );
    assert_eq!(
        adapters::claude::render("UserPromptSubmit", &reply),
        "",
        "plain stdout would reach the model"
    );
    assert_eq!(
        adapters::claude::render("PreToolUse", &Reply::default()),
        "",
        "nothing to say, nothing printed"
    );
}

#[test]
fn a_refusal_is_said_only_before_a_call() {
    use council_hooks::event::Reply;
    let reply = Reply {
        refusal: Some("no".to_owned()),
        ..Reply::default()
    };
    assert_eq!(adapters::claude::render("PostToolUse", &reply), "");
    assert_eq!(adapters::claude::render("UserPromptSubmit", &reply), "");
}

/// What a hook's text carries whole, per agent, as measured on that agent: Claude Code in
/// characters with a refusal wide enough to drain a queue, Codex in bytes with none and a held
/// turn's reason cut at the same bytes, Qwen Code in escaped UTF-16 units
/// (knowledge/note/554010f0332e4c46839d6833220adc27, knowledge/note/25772a560c844e75988872e0fd76bf60).
#[test]
fn each_profile_declares_the_channels_measured_on_its_agent() {
    use council_hooks::channel::{Channel, Channels};
    let channels = |id: &str| adapters::for_agent(id).unwrap().1.channels();
    assert_eq!(
        channels("claude-code"),
        Some(Channels {
            beside: Channel::chars(8_000),
            wide: Some(Channel::chars(180_000)),
            hold: None,
        })
    );
    assert_eq!(
        channels("codex"),
        Some(Channels {
            beside: Channel::bytes(9_900),
            wide: None,
            hold: Some(Channel::bytes(9_900)),
        })
    );
    assert_eq!(
        channels("qwen-code"),
        Some(Channels {
            beside: Channel::escaped_utf16(24_500),
            wide: None,
            hold: None,
        })
    );
}

#[test]
fn copilot_declares_a_side_of_the_call_wide_enough_for_a_whole_file_context() {
    use council_hooks::channel::{Channel, Channels};
    assert_eq!(
        adapters::for_agent("copilot-cli").unwrap().1.channels(),
        Some(Channels {
            beside: Channel::chars(180_000),
            wide: None,
            hold: None,
        }),
        "Copilot 1.0.118 carried a PreToolUse text of 400 000 characters whole, so a file's context \
         goes beside the call at the size Claude Code is handed one whole, and nothing is queued \
         (knowledge/note/5ab4100d3b004539a002b3dd9cbcbe58)"
    );
}

/// The same for the agents of their own dialects whose turn's end the checklist holds, measured
/// 2026-11-27 (knowledge/note/8c18558295374554aac61d89ebe42d94); Cursor by its documentation.
#[test]
fn grok_gemini_and_cursor_declare_what_their_held_turn_carries() {
    use council_hooks::channel::{Channel, Channels};
    let channels = |id: &str| adapters::for_agent(id).unwrap().1.channels();
    assert_eq!(
        channels("grok-build"),
        Some(Channels {
            beside: Channel::chars(9_900),
            wide: None,
            hold: Some(Channel::chars(9_900)),
        }),
        "Grok 1.0.92 keeps 10 000 characters of a PostToolUse text and of a held turn's reason \
         (knowledge/note/8c18558295374554aac61d89ebe42d94)"
    );
    assert_eq!(
        channels("gemini-cli"),
        None,
        "Gemini CLI 0.70.0 carried 1 500 018 characters whole"
    );
    assert_eq!(
        channels("cursor"),
        None,
        "Cursor's documentation names no limit"
    );
}
