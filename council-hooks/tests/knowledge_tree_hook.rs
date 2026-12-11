//! `knowledge-tree` run as Claude Code runs it, on the payload recorded from Claude Code: the hook
//! finds the project, hands the reading to a detached copy of itself and exits, and the copy POSTs
//! the reading of a real git tree to a stand-in Council. The body's two readers (the gateway's model,
//! graph-service's) are held against it by
//! `tests/unit/test_hooks/test_a_knowledge_write_reports_its_tree.py`.

mod support;

use std::fs;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::Path;
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use council_hooks::fingerprint;
use serde_json::{json, Value};
use support::Sandbox;

const PAYLOAD: &str = include_str!("payloads/claude-code/after-store-knowledge.json");
const FQN: &str =
    "a5000000-0000-4000-8000-000000000005::knowledge/note/f91c829bbd0c498ea6221da65a5e9450";

type Asked = Arc<Mutex<Vec<(String, String)>>>;

/// The project lookup, the project's repositories, and the reading's POST — each request written down.
fn council(asked: Asked) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            let request = read_request(&mut stream);
            let line = request.lines().next().unwrap_or("").to_owned();
            let body = request.split("\r\n\r\n").nth(1).unwrap_or("").to_owned();
            let answer = answer_to(&line);
            asked.lock().unwrap().push((line, body));
            let reply = format!(
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{answer}",
                answer.len()
            );
            let _ = stream.write_all(reply.as_bytes());
        }
    });
    url
}

fn answer_to(line: &str) -> &'static str {
    if line.contains("/hooks/project") {
        r#"{"project_id": "p-1", "matched_by": "name"}"#
    } else if line.starts_with("GET /api/v1/projects/p-1 ") {
        r#"{"repositories": [{"name": "repo", "default_branch": "main"}]}"#
    } else {
        "{}"
    }
}

fn read_request(stream: &mut TcpStream) -> String {
    let mut bytes = Vec::new();
    let mut buffer = [0_u8; 65536];
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    while let Ok(read) = stream.read(&mut buffer) {
        bytes.extend_from_slice(&buffer[..read]);
        if read == 0 || whole(&bytes) {
            break;
        }
    }
    String::from_utf8_lossy(&bytes).into_owned()
}

/// The head is in and the body is as long as the head says.
fn whole(bytes: &[u8]) -> bool {
    let text = String::from_utf8_lossy(bytes);
    let Some((head, body)) = text.split_once("\r\n\r\n") else {
        return false;
    };
    let length = head.lines().find_map(|line| {
        let lower = line.to_lowercase();
        lower.strip_prefix("content-length: ").map(str::to_owned)
    });
    body.len() >= length.and_then(|n| n.trim().parse().ok()).unwrap_or(0)
}

/// `main` with one commit, `work` on top of it, `kept.py` edited and not committed.
fn tree(at: &Path) {
    fs::create_dir_all(at).unwrap();
    let git = |args: &[&str]| {
        let done = Command::new("git")
            .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
            .arg(at)
            .args(args)
            .output()
            .unwrap();
        assert!(done.status.success(), "git {args:?}");
    };
    git(&["init", "-q", "-b", "main"]);
    fs::write(at.join("kept.py"), "a = 1\n").unwrap();
    git(&["add", "."]);
    git(&["commit", "-q", "-m", "first"]);
    git(&["checkout", "-q", "-b", "work"]);
    fs::write(at.join("kept.py"), "a = 2   \n\n").unwrap();
}

fn posted(asked: &Asked) -> Option<Value> {
    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline {
        let seen = asked.lock().unwrap().clone();
        if let Some((_, body)) = seen.iter().find(|(line, _)| line.starts_with("POST ")) {
            return serde_json::from_str(body).ok();
        }
        thread::sleep(Duration::from_millis(50));
    }
    None
}

/// The recorded payload's session directory under the sandbox's state root.
fn session_dir(sandbox: &Sandbox) -> std::path::PathBuf {
    let payload: Value = serde_json::from_str(PAYLOAD).unwrap();
    let session = payload["session_id"].as_str().unwrap();
    Path::new(&sandbox.var("AI_COUNCIL_STATE_ROOT")).join(session)
}

fn sandbox_for(url: &str) -> Sandbox {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    sandbox
}

#[test]
fn the_reading_of_the_writer_s_tree_reaches_council() {
    let asked = Asked::default();
    let mut sandbox = sandbox_for(&council(Arc::clone(&asked)));
    let repo = sandbox.path().join("repo");
    tree(&repo);
    sandbox.set("CLAUDE_PROJECT_DIR", repo.to_str().unwrap());
    let cwd = serde_json::to_string(repo.to_str().unwrap()).unwrap();
    let done = sandbox.hook(
        &["--agent", "claude-code", "knowledge-tree"],
        &PAYLOAD.replace("\"/work\"", &cwd),
    );
    assert_eq!(done.status.code(), Some(0));
    assert!(
        done.stdout.is_empty(),
        "a fire-and-forget hook prints nothing"
    );
    assert!(
        session_dir(&sandbox).is_dir(),
        "the session's directory is made, as every hook makes it"
    );
    let body = posted(&asked).expect("the detached reading was posted");
    assert_eq!(body["fqns"], json!([FQN]));
    the_reading_is_of_the_work(&body["tree"]);
}

/// `kept.py` edited on `work`, which `main` still holds.
fn the_reading_is_of_the_work(reading: &Value) {
    assert_eq!(
        (&reading["state"], &reading["dirty"]),
        (&json!("read"), &json!(["kept.py"]))
    );
    let print = fingerprint::of_file(b"a = 2   \n\n").unwrap();
    assert_eq!(reading["fingerprints"]["kept.py"], print);
    assert_eq!(
        reading["head_ahead"],
        json!({"default": "main", "ahead": "no"})
    );
}

#[test]
fn a_shell_whose_output_names_an_entry_sends_nothing() {
    // An agent whose plugin hands over every tool (opencode, pi): `cat` of a log that holds a tag.
    let asked = Asked::default();
    let sandbox = sandbox_for(&council(Arc::clone(&asked)));
    let payload = PAYLOAD.replace("\"mcp__ai-council__store_knowledge\"", "\"Bash\"");
    assert_ne!(payload, PAYLOAD);
    let done = sandbox.hook(&["--agent", "claude-code", "knowledge-tree"], &payload);
    assert_eq!(done.status.code(), Some(0));
    thread::sleep(Duration::from_millis(500));
    assert!(
        asked.lock().unwrap().is_empty(),
        "{:?}",
        asked.lock().unwrap()
    );
}

#[test]
fn an_answer_naming_no_entry_sends_nothing() {
    let asked = Asked::default();
    let sandbox = sandbox_for(&council(Arc::clone(&asked)));
    let payload = PAYLOAD.replace("knowledge_stored fqn=", "something_else fqn=");
    let done = sandbox.hook(&["--agent", "claude-code", "knowledge-tree"], &payload);
    assert_eq!(done.status.code(), Some(0));
    thread::sleep(Duration::from_millis(500));
    assert!(
        asked.lock().unwrap().is_empty(),
        "{:?}",
        asked.lock().unwrap()
    );
}
