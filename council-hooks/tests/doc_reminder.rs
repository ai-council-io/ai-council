//! `council-hooks doc-reminder` — at a prompt, one line asking to record what changed, as
//! `doc-reminder.sh` said it: only when the project's git tree has a change the exclude pattern
//! does not cover, at most once in ten minutes per session, and never on a prompt event that only
//! continues a turn (Qwen Code runs its prompt event again before every model request of a turn).

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use support::{stdout, Sandbox};

const REMINDER: &str =
    "After completing current task, store knowledge in AI Council (store_knowledge tool).\n";
const CLAUDE_CODE: &[&str] = &["--agent", "claude-code", "doc-reminder"];

fn prompt(session: &str) -> String {
    format!(r#"{{"session_id":"{session}","hook_event_name":"UserPromptSubmit","prompt":"go"}}"#)
}

fn git(dir: &Path, args: &[&str]) {
    let status = Command::new("git")
        .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
        .arg(dir)
        .args(args)
        .env_remove("GIT_DIR")
        .env_remove("GIT_WORK_TREE")
        .status()
        .unwrap();
    assert!(status.success(), "git {args:?}");
}

/// A project with one commit; `change` is then written uncommitted. Claude Code names it in
/// `CLAUDE_PROJECT_DIR`.
fn project(sandbox: &mut Sandbox, change: Option<&str>) -> PathBuf {
    let dir = repository(sandbox, change);
    sandbox.set("CLAUDE_PROJECT_DIR", &dir.display().to_string());
    dir
}

fn repository(sandbox: &Sandbox, change: Option<&str>) -> PathBuf {
    let dir = sandbox.path().join("project");
    fs::create_dir_all(&dir).unwrap();
    git(&dir, &["init", "-q", "-b", "main"]);
    fs::write(dir.join("app.py"), "x = 1\n").unwrap();
    fs::create_dir_all(dir.join("node_modules")).unwrap();
    fs::write(dir.join("node_modules/lib.js"), "1\n").unwrap();
    git(&dir, &["add", "-A"]);
    git(&dir, &["commit", "-q", "-m", "one"]);
    if let Some(path) = change {
        fs::write(dir.join(path), "changed\n").unwrap();
    }
    dir
}

#[test]
fn a_change_in_the_project_is_reminded_of() {
    let mut sandbox = Sandbox::new();
    project(&mut sandbox, Some("app.py"));
    let out = sandbox.hook(CLAUDE_CODE, &prompt("s-1"));
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(stdout(&out), REMINDER);
}

#[test]
fn the_reminder_comes_once_in_ten_minutes_per_session() {
    let mut sandbox = Sandbox::new();
    project(&mut sandbox, Some("app.py"));
    assert_eq!(stdout(&sandbox.hook(CLAUDE_CODE, &prompt("s-1"))), REMINDER);
    assert_eq!(stdout(&sandbox.hook(CLAUDE_CODE, &prompt("s-1"))), "");
    let marker = Path::new(&sandbox.var("AI_COUNCIL_STATE_ROOT")).join("s-1/doc-reminder");
    assert!(
        marker.is_file(),
        "the session's own marker holds the ten minutes"
    );
    assert_eq!(
        stdout(&sandbox.hook(CLAUDE_CODE, &prompt("s-2"))),
        REMINDER,
        "another session is reminded on its own"
    );
}

#[test]
fn a_marker_older_than_ten_minutes_reminds_again() {
    let mut sandbox = Sandbox::new();
    project(&mut sandbox, Some("app.py"));
    let dir = Path::new(&sandbox.var("AI_COUNCIL_STATE_ROOT")).join("s-1");
    fs::create_dir_all(&dir).unwrap();
    let marker = fs::File::create(dir.join("doc-reminder")).unwrap();
    let old = std::time::SystemTime::now() - std::time::Duration::from_secs(11 * 60);
    marker.set_modified(old).unwrap();
    assert_eq!(stdout(&sandbox.hook(CLAUDE_CODE, &prompt("s-1"))), REMINDER);
}

#[test]
fn no_change_an_excluded_change_or_no_repository_says_nothing() {
    let mut sandbox = Sandbox::new();
    project(&mut sandbox, None);
    let out = sandbox.hook(CLAUDE_CODE, &prompt("s-1"));
    assert_eq!(
        out.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert_eq!(stdout(&out), "");

    let mut sandbox = Sandbox::new();
    project(&mut sandbox, Some("node_modules/lib.js"));
    assert_eq!(
        stdout(&sandbox.hook(CLAUDE_CODE, &prompt("s-1"))),
        "",
        "a change the exclude pattern covers is not work"
    );

    let mut sandbox = Sandbox::new();
    let plain = sandbox.path().join("plain");
    fs::create_dir_all(&plain).unwrap();
    sandbox.set("CLAUDE_PROJECT_DIR", &plain.display().to_string());
    assert_eq!(stdout(&sandbox.hook(CLAUDE_CODE, &prompt("s-1"))), "");
}

/// Qwen Code's prompt event again inside a turn, with an empty prompt: nothing new was typed, and a
/// line said there would pile up once per tool call of the turn.
#[test]
fn a_prompt_event_that_continues_a_turn_says_nothing() {
    let mut sandbox = Sandbox::new();
    project(&mut sandbox, Some("app.py"));
    let qwen = &["--agent", "qwen-code", "doc-reminder"];
    let continuation = r#"{"session_id":"s-1","hook_event_name":"UserPromptSubmit","prompt":""}"#;
    assert_eq!(stdout(&sandbox.hook(qwen, continuation)), "");
    assert_eq!(
        stdout(&sandbox.hook(qwen, &prompt("s-1"))),
        REMINDER,
        "the prompt the person typed is reminded, and the continuation did not use the ten minutes"
    );
}

/// The payload an agent recorded, its session's directory replaced by `dir`: these agents name the
/// directory in the payload, not in `CLAUDE_PROJECT_DIR`.
fn recorded_in(agent: &str, name: &str, dir: &Path) -> String {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(agent)
        .join(format!("{name}.json"));
    let text = fs::read_to_string(path).unwrap();
    assert!(
        text.contains("\"/work\""),
        "{agent}/{name}: recorded in /work"
    );
    text.replace(
        "\"/work\"",
        &serde_json::to_string(&dir.display().to_string()).unwrap(),
    )
}

fn reminder_in(out: &str) -> serde_json::Value {
    serde_json::from_str(out.trim_end()).unwrap_or_else(|_| panic!("not JSON: {out:?}"))
}

/// Where each agent's answer carries the line: the event its text reaches the model on, as recorded.
const ANSWERS: &[(&str, &str, &[&str])] = &[
    (
        "gemini-cli",
        "prompt",
        &["hookSpecificOutput", "additionalContext"],
    ),
    (
        "antigravity",
        "prompt",
        &["injectSteps", "0", "systemMessage", "systemMessage"],
    ),
    (
        "grok-build",
        "after-write",
        &["hookSpecificOutput", "additionalContext"],
    ),
    ("opencode", "context", &["system", "0", "text"]),
    ("pi", "prompt", &["message", "content"]),
    ("oh-my-pi", "prompt", &["message", "content"]),
];

fn said_at<'a>(answer: &'a serde_json::Value, at: &[&str]) -> &'a serde_json::Value {
    at.iter()
        .fold(answer, |value, key| match key.parse::<usize>() {
            Ok(index) => &value[index],
            Err(_) => &value[*key],
        })
}

/// Each agent with hooks of its own gets the line on the event where its text reaches the model,
/// in its own answer's shape, read from the directory its payload names.
#[test]
fn every_agent_with_hooks_gets_the_line_in_its_own_answer() {
    for (agent, name, at) in ANSWERS {
        let sandbox = Sandbox::new();
        let dir = repository(&sandbox, Some("app.py"));
        let payload = recorded_in(agent, name, &dir);
        let out = sandbox.hook(&["--agent", agent, "doc-reminder"], &payload);
        let stderr = String::from_utf8_lossy(&out.stderr);
        assert_eq!(out.status.code(), Some(0), "{agent}: {stderr}");
        let answer = reminder_in(&stdout(&out));
        assert_eq!(
            said_at(&answer, at),
            REMINDER.trim_end(),
            "{agent}: {answer}"
        );
    }
}

/// Antigravity's later model calls of a turn continue it; Grok's prompt event has no channel to the
/// model. Neither says the line, and neither spends the ten minutes.
#[test]
fn a_continuation_or_an_event_without_a_channel_says_nothing_and_keeps_the_ten_minutes() {
    for (agent, silent, speaks) in [
        ("antigravity", "continuation", "prompt"),
        ("grok-build", "prompt", "after-write"),
    ] {
        let sandbox = Sandbox::new();
        let dir = repository(&sandbox, Some("app.py"));
        let args = ["--agent", agent, "doc-reminder"];
        let out = sandbox.hook(&args, &recorded_in(agent, silent, &dir));
        assert_eq!(out.status.code(), Some(0), "{agent}");
        assert_eq!(stdout(&out), "", "{agent}/{silent}");
        let out = sandbox.hook(&args, &recorded_in(agent, speaks, &dir));
        assert!(
            stdout(&out).contains("store_knowledge"),
            "{agent}/{speaks}: the ten minutes were spent"
        );
    }
}
