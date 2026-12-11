//! `council-hooks workspace-env-urls` — after a shell call that brought a stack up inside a task's
//! container, the app's URLs from `workspace-env urls`, beside the call for the model. The cases of
//! `workspace-env-urls.sh`'s tests, on the recorded Claude Code payload of a Bash call: silent
//! without the `workspace-env` shim on PATH (every machine outside a Model B container), silent on a
//! command that brings nothing up, and the bring-up still recognised in a command far longer than a
//! pipe buffer.

mod support;

use std::fs;

use serde_json::Value;
use support::{stdout, Sandbox};

const CLAUDE_CODE: &[&str] = &["--agent", "claude-code", "workspace-env-urls"];
const RECORDED: &str = include_str!("payloads/claude-code/after-bash.json");
const URLS: &str = "URL-MAP: http://localhost:8000/";

/// The recorded PostToolUse of a Bash call, with `command` in place of the one it ran.
fn after_bash(command: &str) -> String {
    let mut payload: Value = serde_json::from_str(RECORDED).unwrap();
    payload["tool_input"]["command"] = Value::from(command);
    payload.to_string()
}

/// A `workspace-env` shim first on PATH, answering `urls` with `answer` and anything else with
/// nothing; `pause` seconds before it answers.
fn with_shim(sandbox: &mut Sandbox, answer: &str, pause: u32) {
    let bin = sandbox.path().join("bin");
    fs::create_dir_all(&bin).unwrap();
    let shim = bin.join("workspace-env");
    support::write_executable(
        &shim,
        &format!(
            "#!/bin/sh\nsleep {pause}\n[ \"$1\" = urls ] && printf '%s\\n' '{answer}'\nexit 0\n"
        ),
    );
    sandbox.set("PATH", &format!("{}:/usr/bin:/bin", bin.display()));
}

/// What the model is handed beside the call, or "" when the hook said nothing.
fn context(out: &std::process::Output) -> String {
    let text = stdout(out);
    if text.trim().is_empty() {
        return String::new();
    }
    let answer: Value = serde_json::from_str(&text).unwrap();
    assert_eq!(
        answer["hookSpecificOutput"]["hookEventName"], "PostToolUse",
        "{text}"
    );
    answer["hookSpecificOutput"]["additionalContext"]
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

#[test]
fn a_bring_up_hands_the_model_the_urls() {
    for command in [
        "docker compose up -d",
        "docker compose -f docker-compose.yml up --build",
        "docker-compose up",
        "workspace-env up",
        "DOCKER COMPOSE UP",
    ] {
        let mut sandbox = Sandbox::new();
        with_shim(&mut sandbox, URLS, 0);
        let out = sandbox.hook(CLAUDE_CODE, &after_bash(command));
        assert_eq!(out.status.code(), Some(0), "{command}");
        assert_eq!(
            context(&out),
            format!(
                "Workspace app is up — open these URLs (point your browser/Playwright here):\n{URLS}\n"
            ),
            "{command}"
        );
    }
}

#[test]
fn a_command_that_brings_nothing_up_says_nothing() {
    for command in [
        "pytest -q",
        "git status",
        "docker compose ps",
        "docker compose upgrade",
    ] {
        let mut sandbox = Sandbox::new();
        with_shim(&mut sandbox, URLS, 0);
        let out = sandbox.hook(CLAUDE_CODE, &after_bash(command));
        assert_eq!(out.status.code(), Some(0), "{command}");
        assert_eq!(stdout(&out), "", "{command}");
    }
}

#[test]
fn without_the_shim_it_says_nothing_even_on_a_bring_up() {
    let mut sandbox = Sandbox::new();
    sandbox.set("PATH", "/usr/bin:/bin");
    let out = sandbox.hook(CLAUDE_CODE, &after_bash("docker compose up -d"));
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(stdout(&out), "");
}

#[test]
fn a_bring_up_in_a_command_longer_than_a_pipe_buffer_is_recognised() {
    let long = format!("{}\ndocker compose up -d\n", "echo filler\n".repeat(30_000));
    let mut sandbox = Sandbox::new();
    with_shim(&mut sandbox, URLS, 0);
    let out = sandbox.hook(CLAUDE_CODE, &after_bash(&long));
    assert!(context(&out).contains(URLS), "{}", stdout(&out));
}

#[test]
fn a_shim_with_no_urls_says_nothing() {
    let mut sandbox = Sandbox::new();
    with_shim(&mut sandbox, "", 0);
    let out = sandbox.hook(CLAUDE_CODE, &after_bash("docker compose up -d"));
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(stdout(&out), "");
}

#[test]
fn a_shim_that_hangs_is_left_inside_the_registration_s_time() {
    let mut sandbox = Sandbox::new();
    with_shim(&mut sandbox, URLS, 60);
    let started = std::time::Instant::now();
    let out = sandbox.hook(CLAUDE_CODE, &after_bash("docker compose up -d"));
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(stdout(&out), "");
    assert!(
        started.elapsed() < std::time::Duration::from_secs(19),
        "the registration allows 20 s; the hook took {:?}",
        started.elapsed()
    );
}

#[test]
fn before_the_call_it_says_nothing_even_on_a_bring_up() {
    let mut payload: Value =
        serde_json::from_str(include_str!("payloads/claude-code/before-bash.json")).unwrap();
    payload["tool_input"]["command"] = Value::from("docker compose up -d");
    let mut sandbox = Sandbox::new();
    with_shim(&mut sandbox, URLS, 0);
    let out = sandbox.hook(CLAUDE_CODE, &payload.to_string());
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(stdout(&out), "");
}
