//! `council-hooks task-note` — at session start inside a task stand, the task's working note from
//! Council, as `task-note.sh` printed it. Outside a task (`AI_COUNCIL_TASK_ID` unset) it says nothing
//! and leaves no log line: that is every console session, and "not in a task" is not "no note".

mod support;

use std::fs;

use support::council::Council;
use support::{stdout, Sandbox};

const START: &str = r#"{"session_id":"s-1","hook_event_name":"SessionStart","source":"startup"}"#;
const CLAUDE_CODE: &[&str] = &["--agent", "claude-code", "task-note"];

fn in_task(sandbox: &mut Sandbox, url: &str) {
    sandbox.set("AI_COUNCIL_TASK_ID", "T-1");
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_API_TOKEN", "tok");
}

fn log(sandbox: &Sandbox) -> String {
    fs::read_to_string(sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default()
}

#[test]
fn outside_a_task_it_says_nothing_and_logs_nothing() {
    let sandbox = Sandbox::new();
    let out = sandbox.hook(CLAUDE_CODE, START);
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(stdout(&out), "");
    assert_eq!(log(&sandbox), "");
}

#[test]
fn the_note_arrives_with_when_it_was_written() {
    let answer =
        r#"{"note":"step 3 done\nnext: wire the gate\n\n","updated_at":"2026-11-24T10:00:00Z"}"#;
    let (council, url) = Council::serve(&[("GET /api/v1/tasks/T-1/note", answer)]);
    let mut sandbox = Sandbox::new();
    in_task(&mut sandbox, &url);
    let out = sandbox.hook(CLAUDE_CODE, START);
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(
        stdout(&out),
        "Working note for this task (written 2026-11-24T10:00:00Z) — where the previous session stopped.\n\
         This is scratch state, not verified knowledge: edit it freely with write_task_note, and do NOT\n\
         copy it into store_knowledge.\n\n\
         step 3 done\nnext: wire the gate\n"
    );
    let asked = council.asked();
    assert_eq!(asked.len(), 1, "{asked:?}");
    assert_eq!(asked[0].auth, "Bearer tok");
}

#[test]
fn a_note_without_a_date_says_unknown() {
    let (_council, url) = Council::serve(&[("GET /api/v1/tasks/T-1/note", r#"{"note":"n"}"#)]);
    let mut sandbox = Sandbox::new();
    in_task(&mut sandbox, &url);
    let out = stdout(&sandbox.hook(CLAUDE_CODE, START));
    assert!(
        out.starts_with("Working note for this task (written unknown)"),
        "{out}"
    );
    assert!(out.ends_with("\n\nn\n"), "{out}");
}

#[test]
fn an_empty_note_says_nothing() {
    let (_council, url) = Council::serve(&[(
        "GET /api/v1/tasks/T-1/note",
        r#"{"note":"","updated_at":null}"#,
    )]);
    let mut sandbox = Sandbox::new();
    in_task(&mut sandbox, &url);
    assert_eq!(stdout(&sandbox.hook(CLAUDE_CODE, START)), "");
}

#[test]
fn without_a_key_nothing_is_asked() {
    let (council, url) = Council::serve(&[]);
    let mut sandbox = Sandbox::new();
    in_task(&mut sandbox, &url);
    sandbox.set("AI_COUNCIL_API_TOKEN", "");
    assert_eq!(stdout(&sandbox.hook(CLAUDE_CODE, START)), "");
    assert!(council.asked().is_empty());
}

#[test]
fn a_council_that_does_not_answer_is_said_to_be_unavailable() {
    let port = {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.local_addr().unwrap().port()
    };
    let mut sandbox = Sandbox::new();
    in_task(&mut sandbox, &format!("http://127.0.0.1:{port}"));
    let out = stdout(&sandbox.hook(CLAUDE_CODE, START));
    assert!(
        out.contains("AI Council UNAVAILABLE — Working note for task T-1"),
        "{out}"
    );
}
