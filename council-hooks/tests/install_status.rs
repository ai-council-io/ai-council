//! `council-hooks --agent claude-code install-status` (SessionStart, injected): the line the PERSON
//! sees when this machine's Council install is in trouble — the last self-update did not complete,
//! or the install could not write a level it promised an agent. Silent otherwise. It took over from
//! `install-status.sh` (HK-3.5); the sentences are the ones `report-machine` sends to Council.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use support::{stdout, Sandbox};

const START: &str = r#"{"session_id":"s-1","hook_event_name":"SessionStart","source":"startup"}"#;
const CLAUDE_CODE: &[&str] = &["--agent", "claude-code", "install-status"];

fn hooks_root(sandbox: &Sandbox) -> PathBuf {
    let root = PathBuf::from(sandbox.var("HOME")).join(".claude/hooks");
    fs::create_dir_all(&root).unwrap();
    root
}

fn said(sandbox: &Sandbox) -> String {
    let out = sandbox.hook(CLAUDE_CODE, START);
    assert_eq!(
        out.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let text = stdout(&out);
    if text.is_empty() {
        return String::new();
    }
    let answer: Value = serde_json::from_str(text.trim()).expect("one JSON line");
    assert_eq!(
        answer.as_object().map(|o| o.len()),
        Some(1),
        "only systemMessage: the model is told nothing ({text})"
    );
    answer["systemMessage"].as_str().unwrap().to_owned()
}

#[test]
fn a_machine_with_nothing_wrong_hears_nothing() {
    let sandbox = Sandbox::new();
    let root = hooks_root(&sandbox);
    fs::write(
        root.join(".self-update-status"),
        "last_run=2026-11-25T10:00:00Z verdict=up-to-date\n",
    )
    .unwrap();
    assert_eq!(said(&sandbox), "");
}

#[test]
fn a_failed_self_update_is_named_with_where_to_look() {
    let sandbox = Sandbox::new();
    let root = hooks_root(&sandbox);
    fs::write(
        root.join(".self-update-status"),
        "last_run=2026-11-25T10:00:00Z verdict=update-failed the installer exited 1\n",
    )
    .unwrap();
    let line = said(&sandbox);
    assert!(
        line.starts_with("AI Council: the hooks did not update themselves (update-failed the installer exited 1, 2026-11-25T10:00:00Z)"),
        "{line}"
    );
    assert!(
        line.contains(&format!(
            "The installer output is in {}",
            root.join("self-update.log").display()
        )),
        "{line}"
    );
    let log = fs::read_to_string(sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default();
    assert!(
        log.contains(&format!("STEP: told the person: {line}")),
        "{log}"
    );
}

#[test]
fn a_level_the_install_could_not_write_is_said_one_sentence_each() {
    let sandbox = Sandbox::new();
    let root = hooks_root(&sandbox);
    fs::write(
        root.join(".ai-council-install-refused"),
        "Codex runs without Council's MCP server — the install could not write it: no key.\nQwen Code runs without Council's skill — the install could not write it: read-only\n",
    )
    .unwrap();
    assert_eq!(
        said(&sandbox),
        "AI Council: Codex runs without Council's MCP server — the install could not write it: no key. \
         AI Council: Qwen Code runs without Council's skill — the install could not write it: read-only."
    );
}

#[test]
fn a_reason_with_line_breaks_and_quotes_stays_one_readable_line() {
    let sandbox = Sandbox::new();
    let root = hooks_root(&sandbox);
    fs::write(
        root.join(".self-update-status"),
        "last_run=2026-11-25T10:00:00Z verdict=bad-digest \"x\"\tand\u{1}more\n",
    )
    .unwrap();
    let line = said(&sandbox);
    assert!(line.contains("(bad-digest \"x\" andmore, "), "{line}");
}

/// The verdict words `self_update.rs` writes, read off its calls to `verdict("<word>", …)`.
fn verdicts_written() -> Vec<String> {
    let source = fs::read_to_string(
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("src/hooks/self_update.rs"),
    )
    .unwrap();
    let words: Vec<String> = source
        .split("verdict(\"")
        .skip(1)
        .filter_map(|rest| rest.split('"').next().map(str::to_owned))
        .collect();
    assert!(words.len() >= 10, "{words:?}");
    words
}

/// Every verdict the self-update writes is judged one way: trouble is said, the rest is not. The
/// words are read off the calls in `self_update.rs`, so a verdict added there without a judgement
/// here fails this test by name.
#[test]
fn every_verdict_the_self_update_writes_is_judged_one_way() {
    let words = verdicts_written();
    let trouble = council_hooks::hooks::install_status::UPDATE_TROUBLE;
    let quiet = council_hooks::hooks::install_status::UPDATE_QUIET;
    for word in &words {
        assert!(
            trouble.contains(&word.as_str()) != quiet.contains(&word.as_str()),
            "verdict {word:?} must be in exactly one of the two lists"
        );
    }
    for word in trouble.iter().chain(quiet) {
        assert!(
            words.iter().any(|w| w == word),
            "{word:?} is judged but never written"
        );
    }
    let sandbox = Sandbox::new();
    let root = hooks_root(&sandbox);
    for word in &words {
        fs::write(
            root.join(".self-update-status"),
            format!("last_run=2026-11-25T10:00:00Z verdict={word}\n"),
        )
        .unwrap();
        assert_eq!(
            !said(&sandbox).is_empty(),
            trouble.contains(&word.as_str()),
            "{word}"
        );
    }
}

#[test]
fn the_problems_council_is_told_are_the_sentences_the_person_reads() {
    let sandbox = Sandbox::new();
    let root = hooks_root(&sandbox);
    fs::write(
        root.join(".self-update-status"),
        "last_run=2026-11-25T10:00:00Z verdict=digest-mismatch\n",
    )
    .unwrap();
    fs::write(
        root.join(".ai-council-install-refused"),
        "Codex runs without Council's hooks — the install could not write it: x\n",
    )
    .unwrap();
    let problems = council_hooks::hooks::install_status::problems(&sandbox.env());
    let line = said(&sandbox);
    assert_eq!(problems.len(), 2, "{problems:?}");
    let spoken: Vec<String> = problems
        .iter()
        .map(|p| format!("AI Council: {p}"))
        .collect();
    assert_eq!(line, spoken.join(" "));
}
