//! `council-hooks --agent <agent> completion-check` against a stand-in mcp-server that renders as many
//! characters as `budget_chars` asks (the whole checklist, ~357 KB, when it asks none). An agent that
//! cuts a held turn's reason and drains no queue gets the checklist asked for that channel and held
//! whole, or not at all; never cut, never queued. Measured 2026-11-27: Codex 0.169.0 cuts past
//! 10 000 bytes, in the middle (knowledge/note/366b03e1ee954e1389364581cb24d9be); Grok Build 1.0.92
//! past 10 000 characters, keeping the head (knowledge/note/8c18558295374554aac61d89ebe42d94); Gemini
//! CLI 0.70.0 carried 1 500 018 characters whole.

mod support;

use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::thread;

use serde_json::{json, Value};
use support::{report_edit, stdout, Sandbox};

/// The hold reason Codex 0.169.0 delivers whole, as the adapter declares it.
const HOLD_BYTES: usize = 9_900;
/// The hold reason Grok Build 1.0.92 delivers whole, as the adapter declares it.
const GROK_HOLD_CHARS: usize = 9_900;
/// What the whole checklist of this project measured when no budget was asked (2026-11-27).
const WHOLE: usize = 357_139;

type Budgets = Arc<Mutex<Vec<u64>>>;

/// `fill` repeated as many times as `budget_chars` asks (`WHOLE` when absent), or `fixed` times.
fn council(fill: char, fixed: Option<usize>) -> (String, Budgets) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let budgets: Budgets = Arc::default();
    let seen = Arc::clone(&budgets);
    thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            let (line, sent) = request(&mut stream);
            let body = if line.starts_with("POST /mcp/hooks/completion-check") {
                let asked = budget_of(&sent);
                seen.lock().unwrap().push(asked.unwrap_or(0));
                let count = fixed.unwrap_or(asked.map_or(WHOLE, |n| usize::try_from(n).unwrap()));
                std::iter::repeat_n(fill, count).collect()
            } else {
                String::new()
            };
            let reply = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = stream.write_all(reply.as_bytes());
        }
    });
    (url, budgets)
}

/// The request line and the body of one request.
fn request(stream: &mut std::net::TcpStream) -> (String, String) {
    let mut got = Vec::new();
    let mut buffer = [0_u8; 65536];
    while let Ok(n) = stream.read(&mut buffer) {
        if n == 0 {
            break;
        }
        got.extend_from_slice(&buffer[..n]);
        let text = String::from_utf8_lossy(&got).into_owned();
        if let Some(head_end) = text.find("\r\n\r\n") {
            let length = text[..head_end]
                .lines()
                .find_map(|l| {
                    l.to_ascii_lowercase()
                        .strip_prefix("content-length: ")
                        .map(str::to_owned)
                })
                .and_then(|n| n.trim().parse::<usize>().ok())
                .unwrap_or(0);
            if got.len() >= head_end + 4 + length {
                let line = text.lines().next().unwrap_or_default().to_owned();
                let body = String::from_utf8_lossy(&got[head_end + 4..]).into_owned();
                return (line, body);
            }
        }
    }
    (String::new(), String::new())
}

fn budget_of(body: &str) -> Option<u64> {
    serde_json::from_str::<Value>(body).ok()?["budget_chars"].as_u64()
}

fn world(url: &str) -> Sandbox {
    let mut sandbox = Sandbox::new();
    let project = sandbox.path().join("proj");
    changed_tree(&project);
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    sandbox.set("AI_COUNCIL_RETRIES", "0");
    sandbox.set("CLAUDE_PROJECT_DIR", &project.display().to_string());
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let cache = council_hooks::project::resolution_file(&root, &project, "proj");
    std::fs::create_dir_all(cache.parent().unwrap()).unwrap();
    std::fs::write(cache, "p-1").unwrap();
    report_edit(&sandbox, &project, "s-1", "a.py");
    sandbox
}

fn changed_tree(dir: &Path) {
    std::fs::create_dir_all(dir).unwrap();
    let git = |args: &[&str]| {
        let ok = Command::new("git")
            .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
            .arg(dir)
            .args(args)
            .output()
            .unwrap()
            .status
            .success();
        assert!(ok, "git {args:?}");
    };
    git(&["init", "-q"]);
    std::fs::write(dir.join("a.py"), "x = 1\n").unwrap();
    git(&["add", "a.py"]);
    git(&["commit", "-qm", "one"]);
    std::fs::write(dir.join("a.py"), "x = 2\n").unwrap();
}

/// The end of a turn as `agent` sends it — recorded from the agent where it has its own dialect —
/// and the decision it holds the turn with.
fn turn_end(agent: &str) -> (Value, &'static str) {
    let recorded = |file: &str, session: &str| {
        let path = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/payloads")
            .join(file);
        let mut payload: Value =
            serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        payload[session] = json!("s-1");
        payload["cwd"] = json!("/");
        payload
    };
    match agent {
        "grok-build" => (
            recorded("grok-build/stop-end-turn.json", "sessionId"),
            "block",
        ),
        "gemini-cli" => (recorded("gemini-cli/turn-end.json", "session_id"), "deny"),
        _ => (
            json!({"session_id": "s-1", "hook_event_name": "Stop", "stop_hook_active": false,
                   "transcript_path": "/nonexistent.jsonl", "cwd": "/", "turn_id": "t-1"}),
            "block",
        ),
    }
}

/// The reason the hook held the end of the turn with, as `agent` renders it.
fn held(sandbox: &Sandbox, agent: &str) -> String {
    let (payload, decision) = turn_end(agent);
    let out = sandbox.hook(
        &["--agent", agent, "completion-check"],
        &payload.to_string(),
    );
    let said: Value = serde_json::from_str(stdout(&out).trim()).unwrap_or_else(|_| {
        let log =
            std::fs::read_to_string(sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default();
        panic!("not JSON: {:.300}\nhook log:\n{log}", stdout(&out))
    });
    assert_eq!(said["decision"], decision, "{said}");
    said["reason"].as_str().unwrap_or_default().to_owned()
}

#[test]
fn the_checklist_is_asked_for_the_bytes_codex_carries_and_held_whole() {
    let (url, budgets) = council('ж', None);
    let sandbox = world(&url);
    let reason = held(&sandbox, "codex");
    let asked = budgets.lock().unwrap().clone();
    assert_eq!(asked.len(), 1, "asked once: {asked:?}");
    assert!(
        (4_800..4_950).contains(&asked[0]),
        "half the channel's bytes less the reason's own words: {asked:?}"
    );
    let fill = reason.chars().filter(|c| *c == 'ж').count();
    assert_eq!(fill as u64, asked[0], "the render arrives whole");
    assert!(
        reason.len() <= HOLD_BYTES,
        "{} bytes is past what Codex carries",
        reason.len()
    );
}

#[test]
fn a_checklist_wider_than_two_bytes_a_character_is_asked_again_smaller() {
    let (url, budgets) = council('中', None);
    let sandbox = world(&url);
    let reason = held(&sandbox, "codex");
    let asked = budgets.lock().unwrap().clone();
    assert_eq!(
        asked.len(),
        2,
        "measured, then asked for the share that fits: {asked:?}"
    );
    assert!(asked[1] < asked[0]);
    assert_eq!(
        reason.chars().filter(|c| *c == '中').count() as u64,
        asked[1]
    );
    assert!(reason.len() <= HOLD_BYTES, "{} bytes", reason.len());
}

#[test]
fn a_checklist_that_never_fits_is_not_held_cut_and_the_agent_is_told_what_to_do() {
    let (url, budgets) = council('ж', Some(6_000));
    let sandbox = world(&url);
    let reason = held(&sandbox, "codex");
    assert_eq!(
        budgets.lock().unwrap().len(),
        2,
        "asked twice, then gave up"
    );
    assert!(
        !reason.contains('ж'),
        "no part of it is held: {reason:.200}"
    );
    assert!(
        reason.contains("larger than this agent's channel")
            && reason.contains("check_conventions_before_editing"),
        "{reason}"
    );
    assert!(reason.len() <= HOLD_BYTES);
}

#[test]
fn grok_is_asked_for_the_characters_it_carries_and_held_whole() {
    let (url, budgets) = council('ж', None);
    let sandbox = world(&url);
    let reason = held(&sandbox, "grok-build");
    let asked = budgets.lock().unwrap().clone();
    assert_eq!(asked.len(), 1, "asked once: {asked:?}");
    assert!(
        (9_700..9_900).contains(&asked[0]),
        "the channel's characters less the reason's own words: {asked:?}"
    );
    assert_eq!(
        reason.chars().filter(|c| *c == 'ж').count() as u64,
        asked[0],
        "the render arrives whole"
    );
    assert!(
        reason.chars().count() <= GROK_HOLD_CHARS,
        "{} characters is past what Grok carries",
        reason.chars().count()
    );
}

#[test]
fn a_checklist_that_never_fits_grok_is_not_held_cut() {
    let (url, budgets) = council('x', Some(12_000));
    let sandbox = world(&url);
    let reason = held(&sandbox, "grok-build");
    assert_eq!(
        budgets.lock().unwrap().len(),
        2,
        "asked twice, then gave up"
    );
    assert!(
        !reason.contains("xxxx"),
        "no part of it is held: {reason:.200}"
    );
    assert!(
        reason.contains("larger than this agent's channel"),
        "{reason}"
    );
    assert!(reason.chars().count() <= GROK_HOLD_CHARS);
}

/// Gemini CLI carried 1 500 018 characters whole, and Cursor's documentation names no limit: both
/// are asked the whole checklist, as before.
#[test]
fn gemini_asks_the_whole_checklist_as_before() {
    let (url, budgets) = council('x', Some(40));
    let sandbox = world(&url);
    held(&sandbox, "gemini-cli");
    assert_eq!(*budgets.lock().unwrap(), [0], "no budget_chars");
}

#[test]
fn claude_code_asks_the_whole_checklist_as_before() {
    let (url, budgets) = council('x', Some(40));
    let sandbox = world(&url);
    held(&sandbox, "claude-code");
    assert_eq!(
        *budgets.lock().unwrap(),
        [0],
        "no budget_chars: Claude Code queues the tail"
    );
}

#[test]
fn a_miss_leaves_nothing_in_a_queue_codex_never_drains() {
    let mut sandbox = world("http://127.0.0.1:1");
    sandbox.set("AI_COUNCIL_MCP_URL", "http://127.0.0.1:1/mcp");
    let payload = json!({"session_id": "s-1", "hook_event_name": "Stop", "stop_hook_active": false,
                         "transcript_path": "/nonexistent.jsonl", "cwd": "/", "turn_id": "t-1"});
    let out = sandbox.hook(
        &["--agent", "codex", "completion-check"],
        &payload.to_string(),
    );
    assert_eq!(out.status.code(), Some(0));
    let queue = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT")).join("s-1/pending-delivery");
    let parked = std::fs::read_dir(&queue).map_or(0, |d| d.count());
    assert_eq!(
        parked,
        0,
        "a line for the agent was queued in {}, which nothing drains for Codex",
        queue.display()
    );
}
