//! `knowledge-render-report` on the Stop payload Claude Code handed the live hooks (`stop.json`): the
//! render reports `context.sh` filed in the session's `render-outbox` are POSTed, each as it stands,
//! to `/api/v1/telemetry/hook-events` from a detached copy, and a report is deleted only when Council
//! took it — `knowledge-render-report.sh`'s moves, made by the program.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use support::council::Council;
use support::Sandbox;

const STOP: &str = include_str!("payloads/claude-code/stop.json");
const POST: &str = "POST /api/v1/telemetry/hook-events ";
const ROUTES: &[(&str, &str)] = &[(POST, r#"{"status": "accepted"}"#)];

fn session() -> String {
    let doc: Value = serde_json::from_str(STOP).unwrap();
    doc["session_id"].as_str().unwrap().to_owned()
}

fn root(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"))
}

fn outbox(sandbox: &Sandbox) -> PathBuf {
    root(sandbox).join(session()).join("render-outbox")
}

fn report(dir: &Path, name: &str, delivery: &str) {
    fs::create_dir_all(dir).unwrap();
    let body = json!({"event_type": "knowledge_rendered", "delivery_id": delivery});
    fs::write(dir.join(name), body.to_string()).unwrap();
}

/// `touch -d` on a path, so a file or a directory reads as last changed `ago` before now.
fn aged(path: &Path, ago: &str) {
    let done = Command::new("touch")
        .args(["-d", ago])
        .arg(path)
        .status()
        .unwrap();
    assert!(done.success());
}

fn sandbox_for(url: &str) -> Sandbox {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    sandbox
}

fn stop(sandbox: &Sandbox) {
    let done = sandbox.hook(&["--agent", "claude-code", "knowledge-render-report"], STOP);
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    assert!(
        done.stdout.is_empty(),
        "a fire-and-forget hook prints nothing"
    );
}

fn sent(council: &Council) -> Vec<String> {
    let mut ids: Vec<String> = council
        .asked()
        .iter()
        .filter(|a| a.line.starts_with(POST))
        .map(|a| {
            let body: Value = serde_json::from_str(&a.body).unwrap();
            body["delivery_id"].as_str().unwrap().to_owned()
        })
        .collect();
    ids.sort();
    ids
}

/// Waits until `ready` holds, ten seconds at most: the copy sends after the hook has exited.
fn until(what: &str, ready: impl Fn() -> bool) {
    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline {
        if ready() {
            return;
        }
        thread::sleep(Duration::from_millis(50));
    }
    panic!("{what}");
}

fn names(dir: &Path) -> Vec<String> {
    let mut found: Vec<String> = fs::read_dir(dir)
        .map(|entries| {
            entries
                .flatten()
                .map(|e| e.file_name().to_string_lossy().into_owned())
                .collect()
        })
        .unwrap_or_default();
    found.sort();
    found
}

#[test]
fn the_outbox_is_sent_whole_and_a_report_council_took_is_gone() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    report(&outbox(&sandbox), "context-a.json", "d-a");
    report(&outbox(&sandbox), "context-b.json", "d-b");
    stop(&sandbox);
    until("both reports were sent", || sent(&council).len() == 2);
    assert_eq!(sent(&council), ["d-a", "d-b"]);
    let asked = council.wait_for(POST).unwrap();
    assert_eq!(asked.auth, "Bearer aic_test");
    let session_dir = root(&sandbox).join(session());
    until("the batch is cleared", || {
        names(&session_dir)
            .iter()
            .all(|n| !n.starts_with("render-sending-"))
    });
    assert!(
        names(&outbox(&sandbox)).is_empty(),
        "the reports Council took are gone"
    );
    let answered = fs::read_to_string(session_dir.join("render-report.log")).unwrap();
    assert!(answered.contains("accepted"), "{answered}");
}

#[test]
fn a_report_council_did_not_take_goes_back_to_the_outbox() {
    let sandbox = sandbox_for("http://127.0.0.1:1");
    report(&outbox(&sandbox), "context-a.json", "d-a");
    stop(&sandbox);
    let session_dir = root(&sandbox).join(session());
    until("the batch went back to the outbox", || {
        names(&session_dir)
            .iter()
            .all(|n| !n.starts_with("render-sending-"))
            && names(&outbox(&sandbox)) == ["context-a.json"]
    });
}

#[test]
fn without_a_key_the_reports_stay_and_nothing_is_asked() {
    let (council, url) = Council::serve(ROUTES);
    let mut sandbox = sandbox_for(&url);
    sandbox.set("AI_COUNCIL_API_TOKEN", "");
    report(&outbox(&sandbox), "context-a.json", "d-a");
    stop(&sandbox);
    thread::sleep(Duration::from_millis(500));
    assert!(council.asked().is_empty(), "{:?}", council.asked());
    assert_eq!(names(&outbox(&sandbox)), ["context-a.json"]);
}

#[test]
fn an_abandoned_batch_and_reports_other_sessions_left_are_sent() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    let abandoned = root(&sandbox).join(session()).join("render-sending-1-1");
    report(&abandoned, "context-x.json", "d-abandoned");
    aged(&abandoned, "20 minutes ago");
    let busy = root(&sandbox).join(session()).join("render-sending-2-2");
    report(&busy, "context-y.json", "d-busy");
    report(
        &root(&sandbox).join("orphaned-render-outbox"),
        "s0-context-o.json",
        "d-orphaned",
    );
    let stranded = root(&sandbox).join("other-session").join("render-outbox");
    report(&stranded, "context-s.json", "d-stranded");
    aged(&stranded.join("context-s.json"), "2 hours ago");
    report(&stranded, "context-f.json", "d-fresh");
    stop(&sandbox);
    until("the left reports were sent", || sent(&council).len() == 3);
    assert_eq!(sent(&council), ["d-abandoned", "d-orphaned", "d-stranded"]);
    assert_eq!(
        names(&busy),
        ["context-y.json"],
        "a batch another sender is working on is left alone"
    );
    assert_eq!(
        names(&stranded),
        ["context-f.json"],
        "a report another session may still send is left"
    );
}

#[test]
fn a_turn_with_nothing_to_report_asks_nothing() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    stop(&sandbox);
    thread::sleep(Duration::from_millis(500));
    assert!(council.asked().is_empty(), "{:?}", council.asked());
}
