//! `council-hooks update-notice` — the first hook the program carries (HK-2 step 4), as
//! `update-notice.sh` behaved: print once what the last hooks update replaced, then remove it.
//!
//! The bash version is compared with the program on recorded payloads by the parity instrument
//! (`tests/hook_parity`); these cases pin the branches by answers known before the run.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use support::{stdout, Sandbox};

const PROMPT: &str = r#"{"session_id":"s-1","hook_event_name":"UserPromptSubmit","prompt":"hi"}"#;
/// The registration the installer writes for Claude Code: the agent is named, never guessed (HK-7.7).
const CLAUDE_CODE: &[&str] = &["--agent", "claude-code", "update-notice"];

fn notice(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("HOME")).join(".claude/hooks/.ai-council-update-notice")
}

fn plant(sandbox: &Sandbox, text: &[u8]) -> PathBuf {
    let path = notice(sandbox);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, text).unwrap();
    path
}

fn log(sandbox: &Sandbox) -> String {
    fs::read_to_string(sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default()
}

#[test]
fn without_a_notice_it_says_nothing_and_logs_nothing() {
    let sandbox = Sandbox::new();
    let out = sandbox.hook(CLAUDE_CODE, PROMPT);
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(stdout(&out), "");
    assert!(
        out.stderr.is_empty(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert_eq!(
        log(&sandbox),
        "",
        "the common path leaves before the log, as the bash hook did"
    );
}

/// The common path leaves without reading its payload, as the bash hook did. A payload larger
/// than a pipe holds makes the caller's write meet the closed pipe every time, not only when the
/// hook happens to exit first.
#[test]
fn a_payload_the_common_path_never_reads_is_left_unread() {
    let sandbox = Sandbox::new();
    let prompt = "x".repeat(1 << 20);
    let payload = format!(
        r#"{{"session_id":"s-1","hook_event_name":"UserPromptSubmit","prompt":"{prompt}"}}"#
    );
    let out = sandbox.hook(CLAUDE_CODE, &payload);
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(stdout(&out), "");
}

#[test]
fn a_notice_is_printed_once_without_its_trailing_newlines_and_removed() {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"replaced: doc-reminder.sh\ncopy kept\n\n\n");
    let first = sandbox.hook(CLAUDE_CODE, PROMPT);
    assert_eq!(first.status.code(), Some(0));
    assert_eq!(stdout(&first), "replaced: doc-reminder.sh\ncopy kept\n");
    assert!(!path.exists(), "the notice must be consumed once printed");
    assert_eq!(stdout(&sandbox.hook(CLAUDE_CODE, PROMPT)), "");
    let lines = log(&sandbox);
    assert!(lines.contains("] [update-notice:"), "{lines}");
    for label in [
        "START",
        &format!("INPUT: {PROMPT}"),
        "OUTPUT: replaced: doc-reminder.sh",
        "END exit=0",
    ] {
        assert!(lines.contains(label), "no {label:?} in\n{lines}");
    }
}

#[test]
fn an_empty_notice_is_removed_and_prints_nothing() {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"\n\n");
    let out = sandbox.hook(CLAUDE_CODE, PROMPT);
    assert_eq!((out.status.code(), stdout(&out).as_str()), (Some(0), ""));
    assert!(!path.exists());
    assert!(
        !log(&sandbox).contains("OUTPUT"),
        "bash logs no OUTPUT for an empty notice"
    );
}

#[test]
fn a_nul_byte_is_dropped_as_bash_command_substitution_drops_it() {
    let sandbox = Sandbox::new();
    plant(&sandbox, b"a\0b\n");
    assert_eq!(stdout(&sandbox.hook(CLAUDE_CODE, PROMPT)), "ab\n");
}

#[test]
fn another_agent_s_call_leaves_the_notice_for_claude_code() {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"replaced: x.sh\n");
    let cursor = r#"{"conversation_id":"c","generation_id":"g","cursor_version":"2.0.77","hook_event_name":"beforeSubmitPrompt","prompt":"hi"}"#;
    let out = sandbox.hook(CLAUDE_CODE, cursor);
    assert_eq!((out.status.code(), stdout(&out).as_str()), (Some(0), ""));
    assert!(
        path.exists(),
        "another agent must not consume the person's notice"
    );
    assert!(
        log(&sandbox).contains("STEP: step aside: called by cursor"),
        "{}",
        log(&sandbox)
    );
}

#[test]
fn on_a_tool_event_the_text_rides_in_the_labelled_envelope() {
    let sandbox = Sandbox::new();
    plant(&sandbox, b"replaced: x.sh\n");
    let payload =
        r#"{"session_id":"s-1","hook_event_name":"PreToolUse","tool_name":"Read","tool_input":{}}"#;
    let answer: Value = serde_json::from_str(&stdout(&sandbox.hook(CLAUDE_CODE, payload))).unwrap();
    assert_eq!(answer["hookSpecificOutput"]["hookEventName"], "PreToolUse");
    assert_eq!(
        answer["hookSpecificOutput"]["additionalContext"],
        "replaced: x.sh"
    );
}

#[test]
fn describe_names_it_an_injected_hook() {
    let sandbox = Sandbox::new();
    let answer: Value = serde_json::from_str(&stdout(&sandbox.program(&["describe"]))).unwrap();
    let hooks = answer["hooks"].as_array().unwrap();
    assert!(
        hooks
            .iter()
            .any(|hook| hook["name"] == "update-notice" && hook["mode"] == "injected"),
        "{answer}"
    );
}

fn recorded(agent: &str, name: &str) -> String {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(agent)
        .join(format!("{name}.json"));
    fs::read_to_string(path).unwrap()
}

/// The same hook, three agents, one adapter: each registration names its agent, and the prompt
/// each agent recorded gets the notice once.
#[test]
fn every_agent_of_the_claude_dialect_gets_the_notice_through_its_own_registration() {
    for agent in ["claude-code", "codex", "qwen-code"] {
        let sandbox = Sandbox::new();
        let path = plant(&sandbox, b"replaced: x.sh\n");
        let out = sandbox.hook(
            &["--agent", agent, "update-notice"],
            &recorded(agent, "prompt"),
        );
        assert_eq!(out.status.code(), Some(0), "{agent}");
        assert_eq!(stdout(&out), "replaced: x.sh\n", "{agent}");
        assert!(
            !path.exists(),
            "{agent}: the notice must be consumed once printed"
        );
    }
}

/// There is no road without `--agent`: a registration that does not name its agent is refused in
/// words, and the person's notice stays for a hook that can say which agent it speaks to. Exit 1,
/// never 2 — on PreToolUse 2 blocks the agent's call.
#[test]
fn a_registration_that_names_no_agent_is_refused_and_the_notice_kept() {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"replaced: x.sh\n");
    let out = sandbox.hook(&["update-notice"], PROMPT);
    assert_eq!(out.status.code(), Some(1));
    assert_eq!(stdout(&out), "");
    let said = String::from_utf8_lossy(&out.stderr);
    assert!(said.contains("--agent"), "{said}");
    assert!(path.exists(), "a refused hook must not consume the notice");
}

#[test]
fn an_agent_the_program_cannot_read_is_refused_in_words() {
    for (agent, said) in [("no-such-agent", "no agent"), ("zed", "has no hooks")] {
        let sandbox = Sandbox::new();
        let path = plant(&sandbox, b"replaced: x.sh\n");
        let out = sandbox.hook(&["--agent", agent, "update-notice"], PROMPT);
        assert_eq!(out.status.code(), Some(1), "{agent}");
        let stderr = String::from_utf8_lossy(&out.stderr);
        assert!(stderr.contains(said), "{agent}: {stderr}");
        assert!(path.exists(), "{agent}");
    }
}

/// A Cursor payload under Claude Code's registration is Cursor's (Cursor runs Claude Code's settings):
/// the step-aside line names the agent the registration speaks for.
#[test]
fn the_step_aside_line_names_the_agent_the_registration_speaks_for() {
    let sandbox = Sandbox::new();
    plant(&sandbox, b"replaced: x.sh\n");
    let cursor = r#"{"conversation_id":"c","generation_id":"g","cursor_version":"2.0.77","hook_event_name":"beforeSubmitPrompt","prompt":"hi"}"#;
    sandbox.hook(&["--agent", "claude-code", "update-notice"], cursor);
    assert!(
        log(&sandbox).contains("step aside: called by cursor, not by Claude Code"),
        "{}",
        log(&sandbox)
    );
}

/// Grok Build carries no text to the model from its prompt event (measured on 1.0.92), so the hook
/// registered there must not take the notice it cannot deliver: it stays for the next tool event.
#[test]
fn where_grok_carries_no_text_the_notice_is_kept_for_the_next_tool_event() {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"replaced: x.sh\n");
    let grok = &["--agent", "grok-build", "update-notice"];
    let out = sandbox.hook(grok, &recorded("grok-build", "prompt"));
    assert_eq!((out.status.code(), stdout(&out).as_str()), (Some(0), ""));
    assert!(
        path.exists(),
        "a notice nobody was told must not be removed"
    );
    assert!(
        log(&sandbox).contains("no channel to the model on user_prompt_submit"),
        "{}",
        log(&sandbox)
    );
    let after = sandbox.hook(grok, &recorded("grok-build", "after-shell"));
    assert_eq!(after.status.code(), Some(0));
    let answer: Value = serde_json::from_str(&stdout(&after)).unwrap();
    assert_eq!(answer["hookSpecificOutput"]["hookEventName"], "PostToolUse");
    assert_eq!(
        answer["hookSpecificOutput"]["additionalContext"],
        "replaced: x.sh"
    );
    assert!(!path.exists(), "the notice is consumed once it is printed");
}

/// Crush carries no text to the model from TurnStart (measured on 0.104.0); the notice waits for a
/// tool event, where Crush appends it to the tool's answer.
#[test]
fn where_crush_carries_no_text_the_notice_is_kept_for_the_next_tool_event() {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"replaced: x.sh\n");
    let crush = &["--agent", "crush", "update-notice"];
    let out = sandbox.hook(crush, &recorded("crush", "turn-start"));
    assert_eq!((out.status.code(), stdout(&out).as_str()), (Some(0), ""));
    assert!(
        path.exists(),
        "a notice nobody was told must not be removed"
    );
    let after = sandbox.hook(crush, &recorded("crush", "after-shell"));
    assert_eq!(after.status.code(), Some(0));
    let answer: Value = serde_json::from_str(&stdout(&after)).unwrap();
    assert_eq!(answer["hookSpecificOutput"]["hookEventName"], "PostToolUse");
    assert_eq!(
        answer["hookSpecificOutput"]["additionalContext"],
        "replaced: x.sh"
    );
    assert!(!path.exists(), "the notice is consumed once it is printed");
}

/// Grok runs Claude Code's hooks too (`~/.claude/settings.json`, on by default): Claude Code's
/// registration must leave a Grok call alone, or the notice would be spent on a prompt Grok does
/// not show the model, and the hook would run twice under Grok.
#[test]
fn the_claude_code_registration_grok_imports_steps_aside_and_keeps_the_notice() {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"replaced: x.sh\n");
    for recorded_event in ["prompt", "after-shell"] {
        let out = sandbox.hook(CLAUDE_CODE, &recorded("grok-build", recorded_event));
        assert_eq!(
            (out.status.code(), stdout(&out).as_str()),
            (Some(0), ""),
            "{recorded_event}"
        );
    }
    assert!(path.exists());
    assert!(
        log(&sandbox).contains("step aside: called by grok-build, not by Claude Code"),
        "{}",
        log(&sandbox)
    );
}

/// Hermes carries a hook's text to the model from `pre_llm_call` only, once a turn, as `context`
/// (measured on 0.23.3); a tool event keeps the notice for the next turn.
#[test]
fn hermes_gets_the_notice_as_context_on_its_prompt_event_and_keeps_it_on_a_tool_event() {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"replaced: x.sh\n");
    let hermes = &["--agent", "hermes", "update-notice"];
    let on_tool = sandbox.hook(hermes, &recorded("hermes", "before-shell"));
    assert_eq!(
        (on_tool.status.code(), stdout(&on_tool).as_str()),
        (Some(0), "")
    );
    assert!(
        path.exists(),
        "a tool event carries no text: the notice waits"
    );
    let out = sandbox.hook(hermes, &recorded("hermes", "prompt"));
    assert_eq!(out.status.code(), Some(0));
    let answer: Value = serde_json::from_str(&stdout(&out)).unwrap();
    assert_eq!(answer, serde_json::json!({"context": "replaced: x.sh"}));
    assert!(!path.exists(), "the notice is consumed once it is printed");
}

/// pi and oh-my-pi carry a hook's text to the model from `before_agent_start` only, as the message
/// Council's extension returns (measured on pi 1.6.0 and oh-my-pi 19.1.0); a tool event keeps the
/// notice for the next prompt.
#[test]
fn pi_and_oh_my_pi_get_the_notice_as_a_message_on_their_prompt_event_and_keep_it_on_a_tool_event() {
    for agent in ["pi", "oh-my-pi"] {
        let sandbox = Sandbox::new();
        let path = plant(&sandbox, b"replaced: x.sh\n");
        let args = &["--agent", agent, "update-notice"];
        let on_tool = sandbox.hook(args, &recorded(agent, "before-shell"));
        assert_eq!(
            (on_tool.status.code(), stdout(&on_tool).as_str()),
            (Some(0), ""),
            "{agent}"
        );
        assert!(
            path.exists(),
            "{agent}: a tool event carries no text: the notice waits"
        );
        let out = sandbox.hook(args, &recorded(agent, "prompt"));
        assert_eq!(out.status.code(), Some(0), "{agent}");
        let answer: Value = serde_json::from_str(&stdout(&out)).unwrap();
        assert_eq!(
            answer,
            serde_json::json!({"message": {"customType": "ai-council", "content": "replaced: x.sh", "display": false}}),
            "{agent}"
        );
        assert!(
            !path.exists(),
            "{agent}: the notice is consumed once it is printed"
        );
    }
}

/// opencode carries a plugin's text to the model from `session.context` only, appended to `system`
/// (measured on 2.3.2); a tool hook keeps the notice for the next model call.
#[test]
fn opencode_gets_the_notice_as_system_text_on_its_model_request_and_keeps_it_on_a_tool_hook() {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"replaced: x.sh\n");
    let args = &["--agent", "opencode", "update-notice"];
    let on_tool = sandbox.hook(args, &recorded("opencode", "permission-shell"));
    assert_eq!(
        (on_tool.status.code(), stdout(&on_tool).as_str()),
        (Some(0), "")
    );
    assert!(
        path.exists(),
        "a tool hook carries no text: the notice waits"
    );
    let out = sandbox.hook(args, &recorded("opencode", "context"));
    assert_eq!(out.status.code(), Some(0));
    let answer: Value = serde_json::from_str(&stdout(&out)).unwrap();
    assert_eq!(
        answer,
        serde_json::json!({"system": [{"type": "text", "text": "replaced: x.sh"}]})
    );
    assert!(!path.exists(), "the notice is consumed once it is printed");
}

/// Antigravity carries a hook's text to the model as a `systemMessage` step injected before a model
/// call (measured on 1.5.14); a tool event keeps the notice for the next call.
#[test]
fn antigravity_gets_the_notice_as_a_system_message_before_its_model_call_and_keeps_it_on_a_tool_event(
) {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"replaced: x.sh\n");
    let args = &["--agent", "antigravity", "update-notice"];
    let on_tool = sandbox.hook(args, &recorded("antigravity", "before-shell"));
    assert_eq!(
        (on_tool.status.code(), stdout(&on_tool).as_str()),
        (Some(0), "")
    );
    assert!(
        path.exists(),
        "a tool event carries no text: the notice waits"
    );
    let out = sandbox.hook(args, &recorded("antigravity", "prompt"));
    assert_eq!(out.status.code(), Some(0));
    let answer: Value = serde_json::from_str(&stdout(&out)).unwrap();
    assert_eq!(
        answer,
        serde_json::json!({"injectSteps": [{"systemMessage": {"systemMessage": "replaced: x.sh"}}]})
    );
    assert!(!path.exists(), "the notice is consumed once it is printed");
}

/// Gemini CLI carries a hook's text to the model as `additionalContext` from `BeforeAgent` (measured on
/// 0.70.0); a gate before a tool carries none, so the notice waits.
#[test]
fn gemini_gets_the_notice_as_additional_context_on_its_prompt_event_and_keeps_it_before_a_tool() {
    let sandbox = Sandbox::new();
    let path = plant(&sandbox, b"replaced: x.sh\n");
    let args = &["--agent", "gemini-cli", "update-notice"];
    let on_tool = sandbox.hook(args, &recorded("gemini-cli", "before-shell"));
    assert_eq!(
        (on_tool.status.code(), stdout(&on_tool).as_str()),
        (Some(0), "")
    );
    assert!(
        path.exists(),
        "a gate before a tool carries no text: the notice waits"
    );
    let out = sandbox.hook(args, &recorded("gemini-cli", "prompt"));
    assert_eq!(out.status.code(), Some(0));
    let answer: Value = serde_json::from_str(&stdout(&out)).unwrap();
    assert_eq!(
        answer,
        serde_json::json!({"hookSpecificOutput": {"hookEventName": "BeforeAgent", "additionalContext": "replaced: x.sh"}})
    );
    assert!(!path.exists(), "the notice is consumed once it is printed");
}
