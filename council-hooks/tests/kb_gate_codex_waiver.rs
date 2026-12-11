//! The person's own `/council-without-kb` in Codex's rollout (`kb_waiver::codex`): the command as
//! `codex exec "/council-without-kb"` records it (measured on 0.175.0), the knowledge-base call a
//! `function_call` under the server's namespace, and its answer the `function_call_output` of the
//! same `call_id`. The fixtures are that run, neutralised; the controls are the same recorded lines
//! with one field changed — the shape is Codex's, never a payload written by hand.

mod support;

use std::fs;

use council_hooks::kb_waiver;

use support::Sandbox;

const WAIVER: &str = include_str!("transcripts/codex/rollout-waiver.jsonl");
const OPEN: &str = include_str!("transcripts/codex/rollout-waiver-open.jsonl");
const NO_COMMAND: &str = include_str!("transcripts/codex/rollout.jsonl");
const TOOLS: &[&str] = &["list_knowledge", "get_knowledge"];

fn stands(sandbox: &Sandbox, transcript: &str) -> bool {
    let path = sandbox.path().join("rollout.jsonl");
    fs::write(&path, transcript).unwrap();
    kb_waiver::codex(&path, TOOLS)
}

/// The recorded `response_item` message from the person, not the event that quotes it.
fn command_line() -> &'static str {
    WAIVER
        .lines()
        .find(|line| line.contains("/council-without-kb") && line.contains("\"role\":\"user\""))
        .expect("the recorded command")
}

/// The same rollout with the person's command taken out, so a control can put its own back.
fn without_the_command(source: &str) -> String {
    let kept: Vec<&str> = source
        .lines()
        .filter(|line| !line.contains("/council-without-kb"))
        .collect();
    format!("{}\n", kept.join("\n"))
}

#[test]
fn the_person_s_own_command_waives_the_gate_until_the_base_answers() {
    let sandbox = Sandbox::new();
    assert!(
        stands(&sandbox, OPEN),
        "the person typed `/council-without-kb`, and nothing has asked the base yet"
    );
    assert!(
        !stands(&sandbox, WAIVER),
        "the answer to the first knowledge-base call ends the waiver"
    );
}

#[test]
fn a_conversation_whose_person_typed_no_command_is_not_waived() {
    let sandbox = Sandbox::new();
    assert!(
        !stands(&sandbox, NO_COMMAND),
        "the person's messages carry no `/council-without-kb`"
    );
}

#[test]
fn the_command_must_be_the_person_s_and_stand_alone() {
    let sandbox = Sandbox::new();
    let as_agent = command_line().replace("\"role\":\"user\"", "\"role\":\"assistant\"");
    let prose = command_line().replace(
        "\"text\":\"/council-without-kb\"",
        "\"text\":\"please run /council-without-kb later\"",
    );
    let transcript = format!("{}{as_agent}\n{prose}\n", without_the_command(OPEN));
    assert!(
        !stands(&sandbox, &transcript),
        "the agent's own text and a sentence mentioning the command are not the command"
    );
}

#[test]
fn a_later_command_waives_again_after_the_base_answered() {
    let sandbox = Sandbox::new();
    let again = format!("{WAIVER}{}\n", command_line());
    assert!(
        stands(&sandbox, &again),
        "the person may waive again in the same conversation, as in Claude Code"
    );
}

#[test]
fn the_command_carries_a_message_after_it() {
    let sandbox = Sandbox::new();
    let with_words = command_line().replace(
        "\"text\":\"/council-without-kb\"",
        "\"text\":\"/council-without-kb please carry on\"",
    );
    let transcript = format!("{}{with_words}\n", without_the_command(OPEN));
    assert!(
        stands(&sandbox, &transcript),
        "the command with a message after it is still the command"
    );
}

#[test]
fn the_words_without_the_slash_waive_too() {
    let sandbox = Sandbox::new();
    let bare = command_line().replace(
        "\"text\":\"/council-without-kb\"",
        "\"text\":\"council-without-kb\"",
    );
    let transcript = format!("{}{bare}\n", without_the_command(OPEN));
    assert!(
        stands(&sandbox, &transcript),
        "Codex's window refuses a custom slash command, so the words without it are the form that \
         works there — and `codex exec` takes either"
    );
}

#[test]
fn a_rollout_that_is_not_there_waives_nothing() {
    let sandbox = Sandbox::new();
    let path = sandbox.path().join("absent.jsonl");
    let _ = fs::remove_file(&path);
    assert!(!kb_waiver::codex(&path, TOOLS));
}
