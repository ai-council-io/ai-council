//! `finish-analysis` on payloads recorded from Claude Code and Grok Build: at the end of a turn the hook
//! sends the project's changed files — the list the reanalyze hook wrote, with what `git diff HEAD`
//! shows — as one L4-L10 batch from a detached copy of itself, and records the stand's answer in the
//! line `finish_analysis.sh` wrote, which the smoke leg 16x reads.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::thread;
use std::time::Duration;

use serde_json::{json, Value};
use support::council::Council;
use support::Sandbox;

const STOP: &str = include_str!("payloads/claude-code/stop.json");
const GROK_END: &str = include_str!("payloads/grok-build/stop-end-turn.json");
const GROK_SHUTDOWN: &str = include_str!("payloads/grok-build/stop-shutdown.json");
const ROUTES: &[(&str, &str)] = &[
    (
        "GET /mcp/hooks/project",
        r#"{"project_id": "p-1", "matched_by": "name"}"#,
    ),
    (
        "POST /api/v1/analysis ",
        r#"{"job_id": "", "status": "ignored", "message": "auto-reanalysis disabled"}"#,
    ),
];
const POST: &str = "POST /api/v1/analysis ";

fn git(at: &Path, args: &[&str]) {
    let done = Command::new("git")
        .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
        .arg(at)
        .args(args)
        .output()
        .unwrap();
    assert!(done.status.success(), "git {args:?}");
}

/// The project: a repository with `kept.py` committed and edited since, under `<sandbox>/work`.
fn sandbox_for(url: &str) -> Sandbox {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    let work = sandbox.path().join("work");
    fs::create_dir_all(&work).unwrap();
    fs::write(work.join("kept.py"), "a = 1\n").unwrap();
    git(&work, &["init", "-q", "-b", "main"]);
    git(&work, &["add", "."]);
    git(&work, &["commit", "-q", "-m", "first"]);
    fs::write(work.join("kept.py"), "a = 2\n").unwrap();
    sandbox.set("CLAUDE_PROJECT_DIR", work.to_str().unwrap());
    sandbox
}

fn projects(sandbox: &Sandbox) -> PathBuf {
    Path::new(&sandbox.var("AI_COUNCIL_STATE_ROOT")).join("_projects")
}

/// The list the reanalyze hook would have left: one line per write.
fn listed(sandbox: &Sandbox, lines: &str) {
    fs::create_dir_all(projects(sandbox)).unwrap();
    fs::write(projects(sandbox).join("changed-p-1"), lines).unwrap();
}

fn stop(sandbox: &Sandbox, agent: &str, recorded: &str) {
    let mut doc: Value = serde_json::from_str(recorded).unwrap();
    let work = sandbox.path().join("work");
    if doc.get("cwd").is_some() {
        doc["cwd"] = json!(work);
    }
    let done = sandbox.hook(&["--agent", agent, "finish-analysis"], &doc.to_string());
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    assert!(
        done.stdout.is_empty(),
        "a fire-and-forget hook prints nothing"
    );
}

fn sent(council: &Council) -> Vec<Value> {
    council
        .asked()
        .iter()
        .filter(|a| a.line.starts_with(POST))
        .map(|a| serde_json::from_str(&a.body).unwrap())
        .collect()
}

#[test]
fn the_turn_s_files_reach_council_as_one_batch_and_the_list_is_emptied() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    listed(&sandbox, "src/b.py\nsrc/a.py\nsrc/b.py\n");
    stop(&sandbox, "claude-code", STOP);
    let asked = council.wait_for(POST).expect("the batch was sent");
    assert_eq!(asked.auth, "Bearer aic_test");
    let body: Value = serde_json::from_str(&asked.body).unwrap();
    let layers = ["L4", "L5", "L7", "L8", "L9", "L10"];
    let files = ["kept.py", "src/a.py", "src/b.py"];
    let wanted = json!({"project_id": "p-1", "layers": layers, "changed_files": files});
    assert_eq!(
        body, wanted,
        "the list and git's changes, each once, sorted"
    );
    let list = fs::read_to_string(projects(&sandbox).join("changed-p-1")).unwrap();
    assert_eq!(list, "", "the batch took the list");
}

#[test]
fn the_stand_s_answer_is_recorded_in_the_line_the_smoke_leg_reads() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    stop(&sandbox, "claude-code", STOP);
    council.wait_for(POST).expect("the batch was sent");
    let side = Path::new(&sandbox.var("AI_COUNCIL_HOOK_LOG_FILE"))
        .with_file_name("ai-council-finish-analysis-hook.log");
    let line = support::council::wait_for_text(&side);
    let shape = regex::Regex::new(
        r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} project=p-1 curl=0 \{.*\} HTTP 200\n$",
    )
    .unwrap();
    assert!(shape.is_match(&line), "{line:?}");
    assert!(
        line.contains(r#""message": "auto-reanalysis disabled""#),
        "{line}"
    );
}

#[test]
fn a_second_stop_inside_the_window_sends_only_a_different_set() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    stop(&sandbox, "claude-code", STOP);
    council.wait_for(POST).expect("the first batch was sent");
    stop(&sandbox, "claude-code", STOP);
    thread::sleep(Duration::from_millis(500));
    assert_eq!(
        sent(&council).len(),
        1,
        "the same set inside the window is not sent again"
    );
    listed(&sandbox, "new.py\n");
    stop(&sandbox, "claude-code", STOP);
    thread::sleep(Duration::from_millis(800));
    assert_eq!(
        sent(&council).len(),
        2,
        "a different set overrides the window"
    );
}

/// A Council that takes the connection and never answers: whatever waits on it waits its allowance.
fn silent_council() -> String {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    thread::spawn(move || {
        let mut held = Vec::new();
        for stream in listener.incoming().flatten() {
            held.push(stream);
        }
    });
    url
}

/// `claude -p` exits right after Stop and takes down an async hook still running then (measured on a
/// Mac, 2026-11-27: the hook was cancelled 57 ms after it started finding the project, and the turn's
/// batch never left). So the hook hands the turn to a detached copy before it asks Council anything.
#[test]
fn the_hook_hands_the_turn_over_before_it_asks_council_anything() {
    let sandbox = sandbox_for(&silent_council());
    listed(&sandbox, "src/a.py\n");
    let started = std::time::Instant::now();
    stop(&sandbox, "claude-code", STOP);
    let took = started.elapsed();
    assert!(
        took < Duration::from_millis(750),
        "the hook waited {took:?} — it looked for the project before handing the turn over"
    );
}

#[test]
fn a_stop_that_ends_no_turn_and_a_turn_with_nothing_changed_send_nothing() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    // Grok Build sends Stop a second time when it closes (reason "shutdown"): not the end of a turn.
    stop(&sandbox, "grok-build", GROK_SHUTDOWN);
    git(&sandbox.path().join("work"), &["checkout", "-q", "kept.py"]);
    stop(&sandbox, "claude-code", STOP);
    thread::sleep(Duration::from_millis(500));
    assert!(sent(&council).is_empty(), "{:?}", council.asked());
    listed(&sandbox, "x.py\n");
    stop(&sandbox, "grok-build", GROK_END);
    assert!(
        council.wait_for(POST).is_some(),
        "control: Grok's end of turn sends"
    );
}
