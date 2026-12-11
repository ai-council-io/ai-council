//! `council-hooks channel-probe`: the developer's instrument of AF-350, run as a PreToolUse hook a
//! developer registers by hand. Silent without its sentinel; with one, one shot per session of a
//! self-describing payload — a marker every 1 000 characters naming the marker before it.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use support::{stdout, Sandbox};

const PAYLOAD: &str = r#"{"session_id":"s-probe","hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"ls"}}"#;

fn sentinel(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT")).join("channel-probe")
}

fn arm(sandbox: &Sandbox, line: &str) {
    let file = sentinel(sandbox);
    fs::create_dir_all(file.parent().unwrap()).unwrap();
    fs::write(file, format!("{line}\n")).unwrap();
}

fn fire(sandbox: &Sandbox, payload: &str) -> String {
    let done = sandbox.hook(&["channel-probe"], payload);
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    stdout(&done)
}

/// The markers of `text`: (offset, the offset the marker names before it).
fn chain(text: &str) -> Vec<(String, String)> {
    text.split('\u{ab}')
        .skip(1)
        .map(|mark| {
            let words: Vec<&str> = mark.split_whitespace().collect();
            (words[2].to_owned(), words[4].to_owned())
        })
        .collect()
}

#[test]
fn without_its_sentinel_it_says_nothing() {
    let sandbox = Sandbox::new();
    assert_eq!(fire(&sandbox, PAYLOAD), "");
}

#[test]
fn a_refusal_carries_the_whole_size_as_a_chain_of_markers() {
    let sandbox = Sandbox::new();
    arm(&sandbox, "deny 12000");
    let out: Value = serde_json::from_str(&fire(&sandbox, PAYLOAD)).unwrap();
    let said = &out["hookSpecificOutput"];
    assert_eq!(said["hookEventName"], "PreToolUse");
    assert_eq!(said["permissionDecision"], "deny");
    let reason = said["permissionDecisionReason"].as_str().unwrap();
    assert_eq!(reason.chars().count(), 12_000, "the size is in characters");
    assert!(reason.starts_with("AICPROBE BEGIN mode=deny size=12000\n"));
    assert!(reason.ends_with("\nAICPROBE END mode=deny size=12000\n"));
    let marks = chain(reason);
    assert!(marks.len() >= 11, "{}", marks.len());
    assert_eq!(
        marks[0].1, "------",
        "the first marker names no marker before it"
    );
    for pair in marks.windows(2) {
        assert_eq!(pair[1].1, pair[0].0, "each marker names the one above it");
    }
    let first: usize = marks[0].0.parse().unwrap();
    assert_eq!(
        &reason.chars().skip(first + 1).take(15).collect::<String>(),
        "\u{ab}AICPROBE MARK "
    );
}

#[test]
fn allow_and_system_message_are_the_other_two_shapes() {
    let sandbox = Sandbox::new();
    arm(&sandbox, "allow 3000");
    let out: Value = serde_json::from_str(&fire(&sandbox, PAYLOAD)).unwrap();
    assert_eq!(out["hookSpecificOutput"]["permissionDecision"], "allow");

    let other = Sandbox::new();
    arm(&other, "systemMessage 3000");
    let out: Value = serde_json::from_str(&fire(&other, PAYLOAD)).unwrap();
    let top = out["systemMessage"].as_str().unwrap();
    assert_eq!(top.chars().count(), 3000);
    assert_eq!(
        out["hookSpecificOutput"]["systemMessage"].as_str(),
        Some(top),
        "both placements"
    );
    assert!(out["hookSpecificOutput"]
        .get("permissionDecision")
        .is_none());
}

#[test]
fn it_fires_once_per_session() {
    let sandbox = Sandbox::new();
    arm(&sandbox, "deny 2000");
    assert!(!fire(&sandbox, PAYLOAD).is_empty());
    assert_eq!(
        fire(&sandbox, PAYLOAD),
        "",
        "the second call of the session"
    );
    let other = PAYLOAD.replace("s-probe", "s-other");
    assert!(
        !fire(&sandbox, &other).is_empty(),
        "another session fires again"
    );
}

#[test]
fn a_bad_mode_or_size_does_nothing() {
    for line in ["block 2000", "deny lots", "deny", ""] {
        let sandbox = Sandbox::new();
        arm(&sandbox, line);
        assert_eq!(fire(&sandbox, PAYLOAD), "", "{line:?}");
    }
}

#[test]
fn the_event_named_by_the_payload_is_the_one_answered() {
    let sandbox = Sandbox::new();
    arm(&sandbox, "deny 2000");
    let post = PAYLOAD.replace("PreToolUse", "PostToolUse");
    let out: Value = serde_json::from_str(&fire(&sandbox, &post)).unwrap();
    assert_eq!(out["hookSpecificOutput"]["hookEventName"], "PostToolUse");
}

#[test]
fn it_names_its_sentinel_under_the_state_root_it_is_given() {
    let sandbox = Sandbox::new();
    let done = sandbox.program(&["channel-probe", "--sentinel"]);
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    assert_eq!(
        stdout(&done).trim_end(),
        sentinel(&sandbox).display().to_string()
    );
}
