//! `council-hooks cleanup-dedup` — the session's own state is dropped when the session ENDS, and
//! only then; every run sweeps the sessions abandoned two hours ago. Reports of deliveries that did
//! happen survive both: they move to `orphaned-render-outbox/<session>-<name>`, where the next
//! session's sender adopts them, and a directory whose report could not move is left in place.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use support::Sandbox;

const CLAUDE_CODE: &[&str] = &["--agent", "claude-code", "cleanup-dedup"];

fn event(name: &str, session: &str) -> String {
    format!(r#"{{"session_id":"{session}","hook_event_name":"{name}","source":"compact"}}"#)
}

fn root(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"))
}

fn plant(dir: &Path, name: &str, text: &str) -> PathBuf {
    let path = dir.join(name);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, text).unwrap();
    path
}

fn age(path: &Path, minutes: u64) {
    let then = SystemTime::now() - Duration::from_secs(minutes * 60);
    fs::File::open(path).unwrap().set_modified(then).unwrap();
}

fn run(sandbox: &Sandbox, name: &str, session: &str) {
    let out = sandbox.hook(CLAUDE_CODE, &event(name, session));
    assert_eq!(out.status.code(), Some(0), "{out:?}");
    assert!(
        out.stdout.is_empty(),
        "the hook hands the agent nothing: {out:?}"
    );
}

#[test]
fn a_session_that_ends_leaves_its_reports_and_takes_the_rest() {
    let sandbox = Sandbox::new();
    let own = root(&sandbox).join("s-end");
    plant(&own, "doc-reminder", "");
    plant(&own, "render-outbox/context-a.json", "{}");
    plant(&own, "render-sending-1-2/context-b.json", "{}");
    run(&sandbox, "SessionEnd", "s-end");
    assert!(!own.exists(), "the ended session's state is gone");
    let rescued = root(&sandbox).join("orphaned-render-outbox");
    assert!(rescued.join("s-end-context-a.json").is_file());
    assert!(
        rescued.join("s-end-context-b.json").is_file(),
        "a batch still being sent survives"
    );
}

#[test]
fn a_session_start_keeps_the_live_session_s_state() {
    let sandbox = Sandbox::new();
    let own = plant(&root(&sandbox).join("s-live"), "doc-reminder", "");
    run(&sandbox, "SessionStart", "s-live");
    assert!(
        own.is_file(),
        "a compaction or resume carries the id of the session still running"
    );
}

#[test]
fn an_abandoned_session_is_swept_and_a_fresh_one_is_not() {
    let sandbox = Sandbox::new();
    let state = root(&sandbox);
    let stale = state.join("s-stale");
    plant(&stale, "render-outbox/context-c.json", "{}");
    age(&stale, 121);
    let fresh = plant(&state.join("s-fresh"), "doc-reminder", "");
    let projects = plant(&state.join("_projects"), "cache", "");
    age(&state.join("_projects"), 500);
    let seen_old = plant(&state.join("_projects/reanalyze-seen"), "old", "");
    age(&seen_old, 121);
    let seen_new = plant(&state.join("_projects/reanalyze-seen"), "new", "");
    run(&sandbox, "SessionStart", "s-other");
    assert!(
        !stale.exists(),
        "a session untouched for two hours is swept"
    );
    assert!(state
        .join("orphaned-render-outbox/s-stale-context-c.json")
        .is_file());
    assert!(fresh.is_file(), "a session touched lately stays");
    assert!(
        projects.is_file(),
        "the hooks' own places are never sessions"
    );
    assert!(
        !seen_old.exists(),
        "a re-analysis mark older than two hours expires"
    );
    assert!(seen_new.is_file());
}

/// Codex hands a hook no session end, so the sweep is the only thing that learns one: a session
/// that was reported to Council files its end for the next telemetry send before it is dropped.
#[test]
fn a_reported_session_the_sweep_drops_files_its_end_for_the_next_send() {
    let sandbox = Sandbox::new();
    let state = root(&sandbox);
    let stale = state.join("s-gone");
    plant(&stale, council_hooks::state::TELEMETRY_REPORTED, "p-1\n");
    age(&stale, 121);
    run(&sandbox, "SessionStart", "s-other");
    assert!(!stale.exists(), "the swept session is dropped");
    let filed = state.join(council_hooks::state::ORPHANED_EVENTS);
    let body = fs::read_to_string(filed.join("s-gone-session-end.json")).unwrap();
    let end: serde_json::Value = serde_json::from_str(&body).unwrap();
    assert_eq!(end["session_id"], "s-gone");
    assert_eq!(end["event_type"], "session_end");
    assert_eq!(end["payload"]["how"], "swept");
    assert!(
        end["occurred_at_ms"].as_u64().is_some_and(|at| at > 0),
        "the end is timed by the session's last touch: {end}"
    );
}

/// The control: a session Council never reported is dropped without an end of its own — Council
/// cannot claim a session it never saw.
#[test]
fn a_session_that_was_never_reported_leaves_no_end_behind() {
    let sandbox = Sandbox::new();
    let state = root(&sandbox);
    let stale = state.join("s-quiet");
    plant(&stale, "doc-reminder", "");
    age(&stale, 121);
    run(&sandbox, "SessionStart", "s-other");
    assert!(!stale.exists(), "the session is still dropped");
    let filed = state.join(council_hooks::state::ORPHANED_EVENTS);
    assert!(
        !filed.join("s-quiet-session-end.json").exists(),
        "nothing says a session that was never reported has ended"
    );
}

/// The other control: a live session — reported or not — is not ended by the sweep.
#[test]
fn a_live_session_is_not_ended_by_the_sweep() {
    let sandbox = Sandbox::new();
    let state = root(&sandbox);
    let live = state.join("s-live");
    plant(&live, council_hooks::state::TELEMETRY_REPORTED, "p-1\n");
    run(&sandbox, "SessionStart", "s-other");
    let filed = state.join(council_hooks::state::ORPHANED_EVENTS);
    assert!(
        !filed.join("s-live-session-end.json").exists(),
        "a session touched lately is still running"
    );
    assert!(live.is_dir(), "its state stays");
}

/// A detached sender takes its file out once it is sent; one whose sender died expires.
#[test]
fn a_spooled_file_left_two_hours_expires_and_one_on_its_way_stays() {
    let sandbox = Sandbox::new();
    let spool = root(&sandbox).join("_sending");
    let left = plant(&spool, "telemetry-bodies.1", "{}");
    age(&left, 121);
    let sending = plant(&spool, "telemetry-bodies.2", "{}");
    run(&sandbox, "SessionEnd", "s-ending");
    assert!(!left.exists(), "a spooled file left two hours expires");
    assert!(sending.is_file(), "a file still on its way stays");
}

#[test]
fn a_report_that_cannot_move_keeps_its_session() {
    let sandbox = Sandbox::new();
    let state = root(&sandbox);
    let own = state.join("s-stuck");
    plant(&own, "render-outbox/context-d.json", "{}");
    // The rescue directory is a file, so nothing can be moved into it.
    plant(&state, "orphaned-render-outbox", "not a directory");
    run(&sandbox, "SessionEnd", "s-stuck");
    assert!(
        own.join("render-outbox/context-d.json").is_file(),
        "no report is destroyed"
    );
}

#[test]
fn an_id_that_is_not_one_segment_deletes_nothing() {
    let sandbox = Sandbox::new();
    let victim = plant(&sandbox.path().join("victim"), "keep", "");
    let state = root(&sandbox);
    fs::create_dir_all(&state).unwrap();
    run(&sandbox, "SessionEnd", "../victim");
    run(&sandbox, "SessionEnd", "_projects");
    assert!(victim.is_file());
    let control = plant(&state.join("s-control"), "keep", "");
    run(&sandbox, "SessionEnd", "s-control");
    assert!(!control.exists(), "control: a real id's state is dropped");
}
