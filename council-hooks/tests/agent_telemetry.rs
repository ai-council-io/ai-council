//! `agent-telemetry` run as each agent runs it, on payloads recorded from the agents (Claude Code's
//! `after-read`, `after-bash`, `session-end` from the parity corpus): the session's events reach a
//! stand-in Council one body each from a detached copy — a file by its path in the project, a shell
//! command's written files, the session's start and end with `HEAD`, a prompt's size and never its
//! text — and bodies another hook filed go with them, verbatim. Outside a Council project nothing
//! is sent and a filed body stays.

mod support;

use std::fs;
use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use council_hooks::project::resolution_file;
use serde_json::{json, Value};
use support::council::Council;
use support::Sandbox;

const READ: &str = include_str!("payloads/claude-code/after-read.json");
const BASH: &str = include_str!("payloads/claude-code/after-bash.json");
const BASH_READ: &str = include_str!("payloads/claude-code/after-bash-read.json");
const BASH_OUTSIDE: &str = include_str!("payloads/claude-code/after-bash-outside.json");
const START: &str = include_str!("payloads/claude-code/session-start.json");
const END: &str = include_str!("payloads/claude-code/session-end.json");
const PROMPT: &str = include_str!("payloads/claude-code/prompt.json");
const QWEN_AGAIN: &str = include_str!("payloads/qwen-code/prompt-continuation.json");
const POST: &str = "POST /api/v1/telemetry/hook-events ";
const ROUTES: &[(&str, &str)] = &[
    (
        "GET /mcp/hooks/project",
        r#"{"project_id": "p-1", "matched_by": "name"}"#,
    ),
    (POST, r#"{"status": "accepted"}"#),
];

fn work(sandbox: &Sandbox) -> PathBuf {
    sandbox.path().join("work")
}

/// The recorded payload with `/work` moved into the sandbox.
fn payload(recorded: &str, sandbox: &Sandbox) -> String {
    recorded.replace("/work", work(sandbox).to_str().unwrap())
}

fn session_of(recorded: &str) -> String {
    let doc: Value = serde_json::from_str(recorded).unwrap();
    doc["session_id"].as_str().unwrap().to_owned()
}

fn sandbox_for(url: &str) -> Sandbox {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    sandbox.set("AI_COUNCIL_RETRY_DELAY", "0");
    fs::create_dir_all(work(&sandbox)).unwrap();
    sandbox.set("CLAUDE_PROJECT_DIR", work(&sandbox).to_str().unwrap());
    sandbox
}

fn state_root(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"))
}

/// A resolution some hook cached earlier: what makes the project known without the network.
fn known_project(sandbox: &Sandbox) {
    let file = resolution_file(&state_root(sandbox), &work(sandbox), "work");
    fs::create_dir_all(file.parent().unwrap()).unwrap();
    fs::write(file, "p-1").unwrap();
}

fn outbox(sandbox: &Sandbox, session: &str) -> PathBuf {
    state_root(sandbox).join(session).join("hook-event-outbox")
}

fn run(sandbox: &Sandbox, agent: &str, stdin: &str) {
    let done = sandbox.hook(&["--agent", agent, "agent-telemetry"], stdin);
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    assert!(
        done.stdout.is_empty(),
        "a fire-and-forget hook prints nothing"
    );
}

fn bodies(council: &Council) -> Vec<Value> {
    council
        .asked()
        .iter()
        .filter(|a| a.line.starts_with(POST))
        .map(|a| serde_json::from_str(&a.body).unwrap())
        .collect()
}

/// Waits until `count` bodies arrived, ten seconds at most: the copy sends after the hook exited.
fn sent(council: &Council, count: usize) -> Vec<Value> {
    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline && bodies(council).len() < count {
        thread::sleep(Duration::from_millis(50));
    }
    thread::sleep(Duration::from_millis(300));
    bodies(council)
}

fn now_ms() -> u64 {
    let since = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
    u64::try_from(since.as_millis()).unwrap()
}

#[test]
fn a_read_is_reported_by_its_path_in_the_project_with_the_time_it_fired() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    let before = now_ms();
    run(&sandbox, "claude-code", &payload(READ, &sandbox));
    let got = sent(&council, 1);
    assert_eq!(got.len(), 1, "{got:?}");
    let body = &got[0];
    assert_eq!(body["session_id"], json!(session_of(READ)));
    assert_eq!(body["event_type"], "file_read");
    assert_eq!(
        body["payload"],
        json!({"file_path": "services/api-gateway/src/api_gateway/routes/review.py"})
    );
    let at = body["occurred_at_ms"].as_u64().unwrap();
    assert!(
        at >= before && at <= now_ms(),
        "{at} not in [{before}, now]"
    );
    assert_eq!(council.wait_for(POST).unwrap().auth, "Bearer aic_test");
}

#[test]
fn a_shell_command_is_a_file_edit_of_the_file_it_wrote_and_nothing_it_read() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    let written = work(&sandbox).join("scratchpad/probe/q.sql");
    fs::create_dir_all(written.parent().unwrap()).unwrap();
    fs::write(&written, "select 1;\n").unwrap();
    run(&sandbox, "claude-code", &payload(BASH, &sandbox));
    let got = sent(&council, 1);
    assert_eq!(
        got.len(),
        1,
        "the heredoc's body and the read are no events: {got:?}"
    );
    assert_eq!(got[0]["event_type"], "file_edit");
    assert_eq!(
        got[0]["payload"],
        json!({"file_path": "scratchpad/probe/q.sql"})
    );
}

/// A command that wrote nothing is reported by the project's files it read through its operands:
/// `sed -n … src/hooks/kb_gate.rs` and `grep -n … src/hooks/kb_gate_place.rs`, read from the shell's
/// own directory (`cwd`, `council-hooks/`), not from the project's root.
#[test]
fn a_shell_command_that_wrote_nothing_is_reported_by_the_files_it_read() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    for file in ["src/hooks/kb_gate.rs", "src/hooks/kb_gate_place.rs"] {
        let path = work(&sandbox).join("council-hooks").join(file);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, "// read\n").unwrap();
    }
    run(&sandbox, "claude-code", &payload(BASH_READ, &sandbox));
    let got = sent(&council, 2);
    assert_eq!(got.len(), 2, "{got:?}");
    let mut read: Vec<(&str, &str)> = got
        .iter()
        .map(|body| {
            (
                body["event_type"].as_str().unwrap(),
                body["payload"]["file_path"].as_str().unwrap(),
            )
        })
        .collect();
    read.sort_unstable();
    assert_eq!(
        read,
        [
            ("file_read", "council-hooks/src/hooks/kb_gate.rs"),
            ("file_read", "council-hooks/src/hooks/kb_gate_place.rs"),
        ]
    );
}

/// Control: the same reader on a command that reads only OUTSIDE the project (`cat` of an absolute
/// path elsewhere) records nothing — a read of somebody else's file is no activity on this project.
#[test]
fn a_shell_command_that_read_only_outside_the_project_sends_nothing() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    run(&sandbox, "claude-code", &payload(BASH_OUTSIDE, &sandbox));
    thread::sleep(Duration::from_millis(600));
    assert!(bodies(&council).is_empty(), "{:?}", council.asked());
}

#[test]
fn a_shell_command_whose_file_is_not_there_sends_nothing() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    run(&sandbox, "claude-code", &payload(BASH, &sandbox));
    thread::sleep(Duration::from_millis(600));
    assert!(bodies(&council).is_empty(), "{:?}", council.asked());
}

#[test]
fn the_session_start_finds_the_project_over_the_network_and_names_head() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    let head = commit(&work(&sandbox));
    run(&sandbox, "claude-code", &payload(START, &sandbox));
    let got = sent(&council, 1);
    assert_eq!(got.len(), 1, "{got:?}");
    assert_eq!(got[0]["event_type"], "session_start");
    assert_eq!(
        got[0]["payload"],
        json!({"git_head": head, "project_id": "p-1", "agent": "claude-code"})
    );
}

/// The start names the agent the registration names, so Council records a Codex session as Codex
/// (HK-7.43): its MCP calls arrive under this very session id through the bridge.
#[test]
fn the_session_start_names_the_agent_it_runs_under() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    commit(&work(&sandbox));
    run(&sandbox, "codex", &payload(START, &sandbox));
    let got = sent(&council, 1);
    assert_eq!(got[0]["event_type"], "session_start");
    assert_eq!(got[0]["payload"]["agent"], "codex", "{got:?}");
}

/// A session whose events went to Council is marked in its state directory: the sweep of abandoned
/// sessions reads the mark to know whose end it may file (Codex hands no session end).
#[test]
fn a_reported_session_is_marked_so_the_sweep_can_file_its_end() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    commit(&work(&sandbox));
    run(&sandbox, "codex", &payload(START, &sandbox));
    let got = sent(&council, 1);
    assert_eq!(got[0]["event_type"], "session_start");
    let marker = state_root(&sandbox)
        .join(session_of(START))
        .join(council_hooks::state::TELEMETRY_REPORTED);
    assert!(
        marker.is_file(),
        "the session was reported to Council, and its end may be learned by the sweep"
    );
}

/// The control: a session on this machine that is not a Council project is never marked — Council
/// says nothing about a session it did not see.
#[test]
fn a_session_outside_a_council_project_is_not_marked() {
    let (council, url) = Council::serve(&[]);
    let sandbox = sandbox_for(&url);
    fs::create_dir_all(work(&sandbox)).unwrap();
    run(&sandbox, "claude-code", &payload(START, &sandbox));
    let marker = state_root(&sandbox)
        .join(session_of(START))
        .join(council_hooks::state::TELEMETRY_REPORTED);
    assert!(
        !marker.exists(),
        "nothing was reported, so nothing is marked"
    );
    assert!(bodies(&council).is_empty());
}

#[test]
fn the_session_end_names_head_and_unknown_outside_git() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    run(&sandbox, "claude-code", &payload(END, &sandbox));
    let got = sent(&council, 1);
    assert_eq!(got[0]["event_type"], "session_end");
    assert_eq!(got[0]["payload"], json!({"git_head": "unknown"}));
}

/// pi runs a session end's hooks one after another and Claude Code all at once, so the hook that
/// drops the session's state can come before the detached copy has read what it is to send.
#[test]
fn the_session_end_goes_out_though_the_session_s_state_is_dropped_at_once() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    let end = payload(END, &sandbox);
    run(&sandbox, "claude-code", &end);
    let dropped = sandbox.hook(&["--agent", "claude-code", "cleanup-dedup"], &end);
    assert_eq!(dropped.status.code(), Some(0), "{dropped:?}");
    let session = state_root(&sandbox).join(session_of(END));
    assert!(!session.exists(), "the session's state was not dropped");
    let got = sent(&council, 1);
    assert_eq!(got.len(), 1, "{:?}", council.asked());
    assert_eq!(got[0]["event_type"], "session_end");
}

/// Claude Code runs a session end's hooks at once, so the state can be dropped before this hook
/// carries what another hook filed: the drop rescues it, and the next send takes it out.
#[test]
fn a_body_filed_before_the_session_s_state_was_dropped_still_goes_out() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    let filed =
        r#"{"session_id":"s","event_type":"knowledge_recalled","occurred_at_ms":7,"payload":{}}"#;
    let waiting = outbox(&sandbox, &session_of(END));
    fs::create_dir_all(&waiting).unwrap();
    fs::write(waiting.join("recall-1.json"), format!("{filed}\n")).unwrap();
    let end = payload(END, &sandbox);
    let dropped = sandbox.hook(&["--agent", "claude-code", "cleanup-dedup"], &end);
    assert_eq!(dropped.status.code(), Some(0), "{dropped:?}");
    run(&sandbox, "claude-code", &end);
    let got = sent(&council, 2);
    assert_eq!(got.len(), 2, "{got:?}");
    assert_eq!(got[0]["event_type"], "session_end");
    assert_eq!(got[1], serde_json::from_str::<Value>(filed).unwrap());
}

#[test]
fn a_prompt_is_reported_by_its_size_and_never_by_its_text() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    run(&sandbox, "claude-code", &payload(PROMPT, &sandbox));
    let got = sent(&council, 1);
    let doc: Value = serde_json::from_str(PROMPT).unwrap();
    let text = doc["prompt"].as_str().unwrap();
    assert_eq!(got[0]["event_type"], "user_prompt_length");
    assert_eq!(
        got[0]["payload"],
        json!({"byte_count": text.len().to_string()})
    );
    let wire = council.wait_for(POST).unwrap().body;
    assert!(!wire.contains(text), "the prompt's text went out: {wire}");
}

#[test]
fn a_continuation_of_a_turn_is_no_prompt() {
    let (council, url) = Council::serve(ROUTES);
    let mut sandbox = sandbox_for(&url);
    let dir = work(&sandbox).join("cwd");
    sandbox.set("CLAUDE_PROJECT_DIR", dir.to_str().unwrap());
    let file = resolution_file(&state_root(&sandbox), &dir, "cwd");
    fs::create_dir_all(file.parent().unwrap()).unwrap();
    fs::write(file, "p-1").unwrap();
    run(&sandbox, "qwen-code", &payload(QWEN_AGAIN, &sandbox));
    thread::sleep(Duration::from_millis(600));
    assert!(bodies(&council).is_empty(), "{:?}", council.asked());
}

#[test]
fn a_body_another_hook_filed_goes_out_verbatim_with_the_event() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    let filed =
        r#"{"session_id":"s","event_type":"knowledge_recalled","occurred_at_ms":7,"payload":{}}"#;
    let waiting = outbox(&sandbox, &session_of(READ));
    fs::create_dir_all(&waiting).unwrap();
    fs::write(waiting.join("recall-1.json"), format!("{filed}\n")).unwrap();
    run(&sandbox, "claude-code", &payload(READ, &sandbox));
    let got = sent(&council, 2);
    assert_eq!(got.len(), 2, "{got:?}");
    assert_eq!(got[0]["event_type"], "file_read");
    assert_eq!(got[1], serde_json::from_str::<Value>(filed).unwrap());
    assert!(
        fs::read_dir(&waiting).unwrap().next().is_none(),
        "the outbox was emptied"
    );
}

#[test]
fn outside_a_council_project_nothing_is_sent_and_a_filed_body_waits() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    let waiting = outbox(&sandbox, &session_of(READ));
    fs::create_dir_all(&waiting).unwrap();
    fs::write(waiting.join("recall-1.json"), "{}\n").unwrap();
    run(&sandbox, "claude-code", &payload(READ, &sandbox));
    thread::sleep(Duration::from_millis(600));
    assert!(council.asked().is_empty(), "{:?}", council.asked());
    assert!(waiting.join("recall-1.json").is_file());
}

#[test]
fn without_a_key_nothing_is_sent_and_a_filed_body_waits() {
    let (council, url) = Council::serve(ROUTES);
    let mut sandbox = sandbox_for(&url);
    sandbox.set("AI_COUNCIL_API_TOKEN", "");
    known_project(&sandbox);
    let waiting = outbox(&sandbox, &session_of(READ));
    fs::create_dir_all(&waiting).unwrap();
    fs::write(waiting.join("recall-1.json"), "{}\n").unwrap();
    run(&sandbox, "claude-code", &payload(READ, &sandbox));
    thread::sleep(Duration::from_millis(600));
    assert!(council.asked().is_empty(), "{:?}", council.asked());
    assert!(
        waiting.join("recall-1.json").is_file(),
        "a body is never claimed to be lost"
    );
}

#[test]
fn a_body_council_could_not_take_then_is_sent_again() {
    let (url, posts) = busy_then_taking(2);
    let sandbox = sandbox_for(&url);
    known_project(&sandbox);
    run(&sandbox, "claude-code", &payload(READ, &sandbox));
    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline && posts.load(Ordering::SeqCst) < 3 {
        thread::sleep(Duration::from_millis(50));
    }
    thread::sleep(Duration::from_millis(300));
    assert_eq!(posts.load(Ordering::SeqCst), 3, "two 503s, then taken");
    let side = Path::new(&sandbox.var("AI_COUNCIL_HOOK_LOG_FILE"))
        .with_file_name("ai-council-telemetry-hook.log");
    let said = fs::read_to_string(side).unwrap_or_default();
    assert!(said.contains("accepted"), "{said}");
}

/// A Council that answers 503 to the first `busy` POSTs and takes the rest; how many POSTs came.
fn busy_then_taking(busy: usize) -> (String, Arc<AtomicUsize>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let posts = Arc::new(AtomicUsize::new(0));
    let counted = Arc::clone(&posts);
    thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            let mut buf = [0u8; 65536];
            let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
            let _ = stream.read(&mut buf);
            let seen = counted.fetch_add(1, Ordering::SeqCst);
            let (status, body) = if seen < busy {
                ("503 Service Unavailable", r#"{"detail": "busy"}"#)
            } else {
                ("200 OK", r#"{"status": "accepted"}"#)
            };
            let reply = format!(
                "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = stream.write_all(reply.as_bytes());
        }
    });
    (url, posts)
}

/// `dir` made a git repository with one commit; its `HEAD`.
fn commit(dir: &Path) -> String {
    let git = |args: &[&str]| {
        let done = Command::new("git")
            .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
            .arg(dir)
            .args(args)
            .output()
            .unwrap();
        assert!(done.status.success(), "{done:?}");
        String::from_utf8(done.stdout).unwrap()
    };
    git(&["init", "-q"]);
    git(&["commit", "-q", "--allow-empty", "-m", "c"]);
    git(&["rev-parse", "HEAD"]).trim().to_owned()
}

#[test]
fn a_side_log_that_cannot_be_opened_costs_no_request() {
    let (council, url) = Council::serve(ROUTES);
    let mut sandbox = sandbox_for(&url);
    known_project(&sandbox);
    let in_the_way = sandbox.path().join("a-file");
    fs::write(&in_the_way, "").unwrap();
    sandbox.set(
        "AI_COUNCIL_HOOK_LOG_FILE",
        in_the_way.join("hooks.log").to_str().unwrap(),
    );
    run(&sandbox, "claude-code", &payload(READ, &sandbox));
    let got = sent(&council, 1);
    assert_eq!(
        got.len(),
        1,
        "the request went out though its log cannot be opened"
    );
}
