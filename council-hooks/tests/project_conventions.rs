//! `council-hooks project-conventions` — the project's rules on a prompt, as
//! `project-conventions.sh` asked mcp-server for them: the rotation's cursor and what the window
//! holds travel in the request, the versions the turn carried are recorded, and a continuation of a
//! turn or a background-task notice asks nothing.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{json, Value};
use support::council::Council;
use support::{stdout, Sandbox};

const CLAUDE_CODE: &[&str] = &["--agent", "claude-code", "project-conventions"];
const RULES: &str = "Project rules:\n  [MUST] Rule A, whole. (convention/a)";

struct World {
    sandbox: Sandbox,
    council: Council,
}

fn world(answer: &Value) -> World {
    let (council, url) = Council::serve(&[("POST /mcp/hooks/project-rules", &answer.to_string())]);
    let mut sandbox = Sandbox::new();
    let project = sandbox.path().join("proj");
    fs::create_dir_all(&project).unwrap();
    for (name, value) in [
        ("AI_COUNCIL_URL", url.clone()),
        ("AI_COUNCIL_MCP_URL", format!("{url}/mcp")),
        ("AI_COUNCIL_API_TOKEN", "aic_test".to_owned()),
        ("AI_COUNCIL_RETRIES", "0".to_owned()),
        ("CLAUDE_PROJECT_DIR", project.display().to_string()),
    ] {
        sandbox.set(name, &value);
    }
    let cache = council_hooks::project::resolution_file(&root(&sandbox), &project, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(cache, "p-1").unwrap();
    World { sandbox, council }
}

fn rendered() -> Value {
    json!({"text": RULES, "versions": [["convention/a", 3]], "next_cursor": "convention/b"})
}

fn root(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"))
}

impl World {
    fn transcript(&self, session: &str) -> String {
        self.sandbox
            .path()
            .join(format!("{session}.jsonl"))
            .display()
            .to_string()
    }

    fn prompt(&self, session: &str, prompt: &str) -> String {
        json!({"session_id": session, "hook_event_name": "UserPromptSubmit", "prompt": prompt,
               "transcript_path": self.transcript(session), "cwd": "/"})
        .to_string()
    }

    fn marker(&self, session: &str) -> PathBuf {
        let transcript = self.transcript(session);
        council_hooks::rulebook::marker(
            &root(&self.sandbox),
            session,
            "",
            support::claude_code(&transcript),
            "p-1",
        )
        .unwrap()
    }

    fn asked(&self) -> Vec<Value> {
        self.council
            .asked()
            .into_iter()
            .filter(|a| a.line.starts_with("POST /mcp/hooks/project-rules"))
            .map(|a| serde_json::from_str(&a.body).unwrap())
            .collect()
    }
}

fn beside(path: &Path, suffix: &str) -> PathBuf {
    PathBuf::from(format!("{}.{suffix}", path.display()))
}

#[test]
fn a_prompt_brings_the_rules_and_the_window_records_what_it_carried() {
    let world = world(&rendered());
    let out = world.sandbox.hook(CLAUDE_CODE, &world.prompt("s-1", "go"));
    assert_eq!(out.status.code(), Some(0));
    assert_eq!(stdout(&out), format!("{RULES}\n"));
    let asked = world.asked();
    assert_eq!(asked.len(), 1);
    assert_eq!(asked[0]["channel"], "rules_per_prompt");
    assert_eq!(asked[0]["budget_chars"], 8000);
    assert_eq!(asked[0]["cursor"], "", "the rotation starts from the top");
    let session = root(&world.sandbox).join("s-1");
    assert_eq!(
        fs::read_to_string(session.join("project-rules-cursor-p-1")).unwrap(),
        "convention/b"
    );
    let by_prompt = beside(&world.marker("s-1"), "by-prompt");
    assert_eq!(fs::read_to_string(by_prompt).unwrap(), "convention/a\t3\n");
}

#[test]
fn the_next_prompt_carries_the_cursor_and_what_earlier_prompts_brought() {
    let world = world(&rendered());
    world.sandbox.hook(CLAUDE_CODE, &world.prompt("s-1", "go"));
    world
        .sandbox
        .hook(CLAUDE_CODE, &world.prompt("s-1", "again"));
    let asked = world.asked();
    assert_eq!(asked[1]["cursor"], "convention/b");
    assert_eq!(asked[1]["held"], json!({"convention/a": "3"}));
    assert!(asked[1].get("window").is_none());
}

#[test]
fn with_the_rulebook_in_the_window_its_record_is_sent_and_merged_into() {
    let world = world(&rendered());
    let marker = world.marker("s-1");
    fs::create_dir_all(marker.parent().unwrap()).unwrap();
    fs::write(&marker, "").unwrap();
    let versions = beside(&marker, "versions");
    fs::write(&versions, "convention/a\t2\nconvention/z\t1\n").unwrap();
    world.sandbox.hook(CLAUDE_CODE, &world.prompt("s-1", "go"));
    let asked = world.asked();
    assert_eq!(
        asked[0]["window"],
        json!({"convention/a": "2", "convention/z": "1"})
    );
    assert_eq!(asked[0]["held"], json!({}));
    assert_eq!(
        fs::read_to_string(versions).unwrap(),
        "convention/a\t3\nconvention/z\t1\n"
    );
    assert!(!beside(&marker, "by-prompt").exists());
}

#[test]
fn a_background_task_notice_and_a_continuation_ask_nothing() {
    let world = world(&rendered());
    let notice = world.prompt("s-1", "<task-notification>done</task-notification>");
    assert_eq!(stdout(&world.sandbox.hook(CLAUDE_CODE, &notice)), "");
    let qwen = ["--agent", "qwen-code", "project-conventions"];
    let continuation = world.prompt("s-1", "");
    assert_eq!(stdout(&world.sandbox.hook(&qwen, &continuation)), "");
    assert!(world.asked().is_empty());
    let typed = world.prompt("s-1", "go");
    assert_eq!(
        stdout(&world.sandbox.hook(&qwen, &typed)),
        format!("{RULES}\n")
    );
}

#[test]
fn an_agent_whose_channel_counts_bytes_asks_for_what_fits_whole() {
    let world = world(&rendered());
    let codex = ["--agent", "codex", "project-conventions"];
    world.sandbox.hook(&codex, &world.prompt("s-1", "go"));
    let asked = world.asked();
    assert_eq!(asked[0]["budget_chars"], 4950);
    assert_eq!(asked[0]["session_id"], "s-1");
    assert_eq!(asked[0]["project"], "p-1");
}

/// Factory Droid carries nothing beside a call (a file's knowledge goes by refusal), and its prompt's
/// plain text whole to 400 000 characters: the side of a call does not bound the prompt.
#[test]
fn an_agent_that_carries_nothing_beside_a_call_still_asks_the_prompt_s_whole_budget() {
    let world = world(&rendered());
    let droid = ["--agent", "factory-droid", "project-conventions"];
    let out = world.sandbox.hook(&droid, &world.prompt("s-1", "go"));
    assert_eq!(stdout(&out), format!("{RULES}\n"));
    assert_eq!(world.asked()[0]["budget_chars"], 8000);
}

#[test]
fn a_spent_session_is_told_once_and_given_no_rules() {
    let world = world(&json!({"text": "", "session_spent": true, "person_has_limits": true}));
    let first = stdout(&world.sandbox.hook(CLAUDE_CODE, &world.prompt("s-1", "go")));
    assert!(
        first.starts_with("AI Council: this session has used the context-delivery total"),
        "{first}"
    );
    let second = stdout(&world.sandbox.hook(CLAUDE_CODE, &world.prompt("s-1", "go")));
    assert_eq!(second, "");
}

#[test]
fn a_council_that_does_not_answer_is_told_as_unavailable() {
    let mut world = world(&rendered());
    world
        .sandbox
        .set("AI_COUNCIL_MCP_URL", "http://127.0.0.1:9/mcp");
    let out = stdout(&world.sandbox.hook(CLAUDE_CODE, &world.prompt("s-1", "go")));
    assert!(
        out.starts_with("\n⚠️ **AI Council UNAVAILABLE — Project-scope conventions for proj**"),
        "{out}"
    );
}

/// A Council that accepts a connection and says nothing (HK-7.44); it counts what it accepted.
fn silent_council() -> (String, std::sync::Arc<std::sync::atomic::AtomicUsize>) {
    use std::sync::atomic::{AtomicUsize, Ordering};
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/mcp", listener.local_addr().unwrap());
    let accepted = std::sync::Arc::new(AtomicUsize::new(0));
    let counter = std::sync::Arc::clone(&accepted);
    std::thread::spawn(move || {
        let mut held = Vec::new();
        for stream in listener.incoming().flatten() {
            counter.fetch_add(1, Ordering::SeqCst);
            held.push(stream);
        }
    });
    (url, accepted)
}

#[test]
fn a_silent_council_holds_one_prompt_and_not_the_next() {
    use std::sync::atomic::Ordering;
    use std::time::{Duration, Instant};
    let mut world = world(&rendered());
    let (url, accepted) = silent_council();
    world.sandbox.set("AI_COUNCIL_MCP_URL", &url);
    world.sandbox.set("AI_COUNCIL_TIMEOUT", "1");
    world.sandbox.set("AI_COUNCIL_RETRIES", "5");
    let first = stdout(&world.sandbox.hook(CLAUDE_CODE, &world.prompt("s-1", "go")));
    assert!(first.contains("AI Council UNAVAILABLE"), "{first}");
    let started = Instant::now();
    let second = stdout(
        &world
            .sandbox
            .hook(CLAUDE_CODE, &world.prompt("s-1", "again")),
    );
    let spent = started.elapsed();
    assert!(
        spent < Duration::from_millis(900),
        "it waited again: {spent:?}"
    );
    assert!(
        second.contains("AI Council is not answering on this machine"),
        "{second}"
    );
    assert_eq!(accepted.load(Ordering::SeqCst), 1, "it asked again");
}

/// A gateway that answers 503 to everything; it counts the requests.
fn away_gateway() -> (String, std::sync::Arc<std::sync::atomic::AtomicUsize>) {
    use std::io::{Read, Write};
    use std::sync::atomic::{AtomicUsize, Ordering};
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/mcp", listener.local_addr().unwrap());
    let asked = std::sync::Arc::new(AtomicUsize::new(0));
    let counter = std::sync::Arc::clone(&asked);
    std::thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            counter.fetch_add(1, Ordering::SeqCst);
            let mut buffer = [0_u8; 65536];
            let _ = stream.read(&mut buffer);
            let _ = stream.write_all(
                b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}",
            );
        }
    });
    (url, asked)
}

#[test]
fn a_gateway_that_says_council_is_away_is_asked_once() {
    let mut world = world(&rendered());
    let (url, asked) = away_gateway();
    world.sandbox.set("AI_COUNCIL_MCP_URL", &url);
    world.sandbox.set("AI_COUNCIL_RETRIES", "5");
    let out = stdout(&world.sandbox.hook(CLAUDE_CODE, &world.prompt("s-1", "go")));
    assert!(out.contains("AI Council UNAVAILABLE"), "{out}");
    let count = asked.load(std::sync::atomic::Ordering::SeqCst);
    assert_eq!(count, 1, "a 503 was retried while the person waited");
}
