//! `session-link` run as Claude Code runs it, on a payload recorded from Claude Code
//! (`tests/payloads/claude-code/after-get-knowledge.json`, from the parity corpus): the hook reports
//! that this client session observed a knowledge tool, through a detached copy of itself, to a
//! stand-in Council — and only for Council's knowledge tools, whatever the agent calls them.

mod support;

use std::io::{Read, Write};
use std::net::TcpListener;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use council_hooks::council_tools::bare;
use council_hooks::hooks::session_link::linked_tool;
use serde_json::{json, Value};
use support::Sandbox;

const PAYLOAD: &str = include_str!("payloads/claude-code/after-get-knowledge.json");

type Asked = Arc<Mutex<Vec<(String, String, String)>>>;

/// Answers 200 to anything and writes down the request line, its Authorization and its body.
fn council(asked: Asked) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            stream
                .set_read_timeout(Some(Duration::from_secs(2)))
                .unwrap();
            let text = read_request(&mut stream);
            let line = text.lines().next().unwrap_or("").to_owned();
            let auth = text
                .lines()
                .find_map(|l| {
                    l.strip_prefix("authorization: ")
                        .or_else(|| l.strip_prefix("Authorization: "))
                })
                .unwrap_or("")
                .to_owned();
            let body = text.split("\r\n\r\n").nth(1).unwrap_or("").to_owned();
            asked.lock().unwrap().push((line, auth, body));
            let _ = stream
                .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}");
        }
    });
    url
}

/// The whole request: the head, then as much body as its Content-Length says.
fn read_request(stream: &mut std::net::TcpStream) -> String {
    let mut bytes = Vec::new();
    let mut buffer = [0_u8; 65536];
    while let Ok(read) = stream.read(&mut buffer) {
        bytes.extend_from_slice(&buffer[..read]);
        if read == 0 || whole(&bytes) {
            break;
        }
    }
    String::from_utf8_lossy(&bytes).into_owned()
}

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

fn posted(asked: &Asked) -> Option<(String, String, Value)> {
    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline {
        if let Some((line, auth, body)) = asked.lock().unwrap().first().cloned() {
            return Some((
                line,
                auth,
                serde_json::from_str(&body).unwrap_or(Value::Null),
            ));
        }
        thread::sleep(Duration::from_millis(50));
    }
    None
}

fn sandbox_for(url: &str) -> Sandbox {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    sandbox
}

#[test]
fn the_tool_s_own_name_is_read_out_of_every_agent_s_form() {
    for name in [
        "mcp__ai-council__get_knowledge",
        "mcp__ai_council__get_knowledge",
        "mcp_ai-council_get_knowledge",
        "ai-council__get_knowledge",
        "ai-council_get_knowledge",
        // GitHub Copilot CLI 1.0.118: `<server>-<tool>`, recorded in tests/payloads/copilot-cli/.
        "ai-council-get_knowledge",
    ] {
        assert_eq!(bare(name), Some("get_knowledge"), "{name}");
    }
    for name in [
        "get_knowledge",
        "mcp__other__get_knowledge",
        "mcp__my-ai-council__get_knowledge",
        "Bash",
    ] {
        assert_eq!(bare(name), None, "{name}");
    }
}

#[test]
fn only_the_tools_that_hand_knowledge_over_are_linked() {
    for tool in [
        "list_knowledge",
        "get_knowledge",
        "brief_me_on",
        "list_conventions",
        "ask_question",
        "store_knowledge",
    ] {
        assert_eq!(linked_tool(&format!("mcp__ai-council__{tool}")), Some(tool));
    }
    for name in [
        "mcp__ai-council__grep_code",
        "mcp__ai-council__update_knowledge",
        "Bash",
    ] {
        assert_eq!(linked_tool(name), None, "{name}");
    }
}

#[test]
fn the_observation_reaches_council_from_a_detached_copy() {
    let asked = Asked::default();
    let sandbox = sandbox_for(&council(Arc::clone(&asked)));
    let done = sandbox.hook(&["--agent", "claude-code", "session-link"], PAYLOAD);
    assert_eq!(done.status.code(), Some(0));
    assert!(
        done.stdout.is_empty(),
        "a fire-and-forget hook prints nothing"
    );
    let (line, auth, body) = posted(&asked).expect("the link was posted");
    assert!(
        line.starts_with("POST /api/v1/telemetry/session-link "),
        "{line}"
    );
    assert_eq!(auth, "Bearer aic_test");
    let session: Value = serde_json::from_str(PAYLOAD).unwrap();
    let wanted = json!({"client_session_id": session["session_id"], "tool_name": "get_knowledge"});
    assert_eq!(body, wanted);
}

#[test]
fn a_tool_that_hands_no_knowledge_over_and_a_run_without_a_key_send_nothing() {
    let asked = Asked::default();
    let mut sandbox = sandbox_for(&council(Arc::clone(&asked)));
    let other = PAYLOAD.replace(
        "mcp__ai-council__get_knowledge",
        "mcp__ai-council__grep_code",
    );
    assert_ne!(other, PAYLOAD);
    assert_eq!(
        sandbox
            .hook(&["--agent", "claude-code", "session-link"], &other)
            .status
            .code(),
        Some(0)
    );
    sandbox.set("AI_COUNCIL_API_TOKEN", "");
    assert_eq!(
        sandbox
            .hook(&["--agent", "claude-code", "session-link"], PAYLOAD)
            .status
            .code(),
        Some(0)
    );
    thread::sleep(Duration::from_millis(500));
    assert!(
        asked.lock().unwrap().is_empty(),
        "{:?}",
        asked.lock().unwrap()
    );
}
