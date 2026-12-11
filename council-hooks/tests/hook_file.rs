//! `council-hooks hook-file <file>`: the hooks of one event, run from a hook file of Council's — the
//! form Cline runs (one file per event; Cline appends the file's path to the `#!` line it reads).
//! The payloads are Cline's own (`tests/payloads/cline/`, recorded on Cline CLI 3.0.76).

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{json, Value};
use support::{stdout, Sandbox};

fn payload(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads/cline")
        .join(format!("{name}.json"));
    fs::read_to_string(&path).unwrap()
}

fn notice(sandbox: &Sandbox) -> PathBuf {
    let path = PathBuf::from(sandbox.var("HOME")).join(".claude/hooks/.ai-council-update-notice");
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    path
}

/// A hook file as the installer writes it: the `#!` line, then the registration.
fn hook_file(sandbox: &Sandbox, event: &str, hooks: &Value) -> PathBuf {
    let path = sandbox.path().join(event);
    let body = json!({"agent": "cline", "event": event, "hooks": hooks});
    fs::write(&path, format!("#!/x/council-hooks hook-file\n{body:#}\n")).unwrap();
    path
}

fn run(sandbox: &Sandbox, file: &Path, payload: &str) -> std::process::Output {
    sandbox.hook(&["hook-file", file.to_str().unwrap()], payload)
}

#[test]
fn each_listed_hook_runs_and_their_answers_are_one_answer_cline_reads() {
    let sandbox = Sandbox::new();
    fs::write(notice(&sandbox), "replaced: x.sh\n").unwrap();
    let file = hook_file(
        &sandbox,
        "PostToolUse",
        &json!([
            {"hook": "update-notice", "timeout": 5},
            {"hook": "doc-reminder", "timeout": 5},
        ]),
    );
    let out = run(&sandbox, &file, &payload("after-shell"));
    assert_eq!(
        out.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let answer: Value = serde_json::from_str(stdout(&out).trim()).unwrap();
    assert_eq!(answer["contextModification"], "replaced: x.sh");
    assert!(
        !notice(&sandbox).exists(),
        "update-notice ran: the notice is consumed"
    );
}

#[test]
fn a_row_whose_matcher_misses_the_tool_is_not_run() {
    let sandbox = Sandbox::new();
    fs::write(notice(&sandbox), "replaced: x.sh\n").unwrap();
    let file = hook_file(
        &sandbox,
        "PostToolUse",
        &json!([{"hook": "update-notice", "matcher": "^editor$", "timeout": 5}]),
    );
    let out = run(&sandbox, &file, &payload("after-shell"));
    assert_eq!((out.status.code(), stdout(&out).as_str()), (Some(0), ""));
    assert!(
        notice(&sandbox).exists(),
        "the row was skipped: run_commands is not editor"
    );

    let out = run(&sandbox, &file, &payload("after-edit"));
    let answer: Value = serde_json::from_str(stdout(&out).trim()).unwrap();
    assert_eq!(answer["contextModification"], "replaced: x.sh");
}

/// On an event with no tool a row with a matcher has nothing to match, so it is not run.
#[test]
fn a_row_with_a_matcher_is_not_run_on_an_event_without_a_tool() {
    let sandbox = Sandbox::new();
    let marker = notice(&sandbox);
    fs::write(&marker, "replaced: x.sh\n").unwrap();
    let file = hook_file(
        &sandbox,
        "TaskComplete",
        &json!([{"hook": "update-notice", "matcher": ".*", "timeout": 5}]),
    );
    let out = run(&sandbox, &file, &payload("turn-end"));
    assert_eq!((out.status.code(), stdout(&out).as_str()), (Some(0), ""));
    assert!(marker.exists());
}

#[test]
fn a_file_that_names_no_agent_is_refused_in_words() {
    let sandbox = Sandbox::new();
    let file = sandbox.path().join("PostToolUse");
    fs::write(&file, "#!/x/council-hooks hook-file\n{\"hooks\": []}\n").unwrap();
    let out = run(&sandbox, &file, &payload("after-shell"));
    assert_eq!(out.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&out.stderr).contains("names no agent"));
}
