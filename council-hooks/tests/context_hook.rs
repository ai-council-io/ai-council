//! `council-hooks --agent claude-code context` end to end: Claude Code's own recorded PreToolUse
//! payload for a Read, aimed at a file of a project in the sandbox, against a stand-in mcp-server
//! that records what it was asked. Each way out leaves the outcome the knowledge-base gate reads.

mod support;

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::thread;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

type Asked = Arc<Mutex<Vec<String>>>;

/// A stand-in mcp-server: every request is recorded whole; `/mcp/hooks/file-context` answers
/// `status` and `body`.
fn council(status: u16, body: String) -> (String, Asked) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let asked: Asked = Arc::default();
    let seen = Arc::clone(&asked);
    thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            let request = read_request(&mut stream);
            seen.lock().unwrap().push(request);
            let reply = format!(
                "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = stream.write_all(reply.as_bytes());
        }
    });
    (url, asked)
}

fn read_request(stream: &mut TcpStream) -> String {
    let mut got = Vec::new();
    let mut buffer = [0_u8; 65536];
    while let Ok(n) = stream.read(&mut buffer) {
        if n == 0 {
            break;
        }
        got.extend_from_slice(&buffer[..n]);
        let text = String::from_utf8_lossy(&got);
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
                break;
            }
        }
    }
    String::from_utf8_lossy(&got).into_owned()
}

fn render(text: &str) -> String {
    json!({"text": text, "convention_keys": ["k1"], "knowledge_shown": [["fqn/a", "0123456789abcdef"]],
           "receipt": "Council: 1 entry about src/a.py", "report": {"r": 1}})
    .to_string()
}

/// A project in the sandbox with `src/a.py`, its id cached as `hook_resolve_project` caches it.
struct World {
    sandbox: Sandbox,
    project: PathBuf,
}

fn world(url: &str) -> World {
    let mut sandbox = Sandbox::new();
    let project = sandbox.path().join("proj");
    std::fs::create_dir_all(project.join("src")).unwrap();
    std::fs::write(project.join("src/a.py"), "x = 1\n").unwrap();
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    sandbox.set("AI_COUNCIL_RETRIES", "0");
    sandbox.set("CLAUDE_PROJECT_DIR", &project.display().to_string());
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let cache = council_hooks::project::resolution_file(&root, &project, "proj");
    std::fs::create_dir_all(cache.parent().unwrap()).unwrap();
    std::fs::write(cache, "p-1\n").unwrap();
    World { sandbox, project }
}

/// Claude Code's recorded Read, about `file`, in the sandbox's session.
fn payload(world: &World, file: &str, call: &str) -> String {
    let recorded =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/payloads/claude-code/before-read.json");
    let mut payload: Value =
        serde_json::from_str(&std::fs::read_to_string(recorded).unwrap()).unwrap();
    payload["tool_input"]["file_path"] = Value::from(file);
    payload["cwd"] = Value::from(world.project.display().to_string());
    payload["tool_use_id"] = Value::from(call);
    payload["transcript_path"] =
        Value::from(world.sandbox.path().join("t.jsonl").display().to_string());
    payload["session_id"] = Value::from("s-ctx");
    payload.to_string()
}

fn ask(world: &World, file: &str, call: &str) -> String {
    let file = if file.starts_with('/') {
        file.to_owned()
    } else {
        world.project.join(file).display().to_string()
    };
    stdout(&world.sandbox.hook(
        &["--agent", "claude-code", "context"],
        &payload(world, &file, call),
    ))
}

/// The outcome the gate reads for `call`: kind, item, place, detail.
fn outcome(world: &World, call: &str) -> Vec<String> {
    let root = PathBuf::from(world.sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let line =
        std::fs::read_to_string(root.join("s-ctx/context-outcome").join(call)).unwrap_or_default();
    line.trim_end_matches('\n')
        .split('\u{1f}')
        .map(str::to_owned)
        .collect()
}

fn session(world: &World) -> PathBuf {
    PathBuf::from(world.sandbox.var("AI_COUNCIL_STATE_ROOT")).join("s-ctx")
}

#[test]
fn a_small_render_goes_beside_the_call_and_is_recorded_for_the_reader() {
    let (url, asked) = council(200, render("Rule A applies to src/a.py."));
    let world = world(&url);
    let said: Value = serde_json::from_str(&ask(&world, "src/a.py", "toolu_1")).unwrap();
    assert_eq!(
        said["hookSpecificOutput"]["additionalContext"],
        "Rule A applies to src/a.py."
    );
    assert_eq!(said["systemMessage"], "Council: 1 entry about src/a.py");
    assert_eq!(outcome(&world, "toolu_1"), ["inline", "", "src/a.py", ""]);
    let request = asked.lock().unwrap().join("\n");
    assert!(
        request.contains("POST /mcp/hooks/file-context?path=src/a.py&branch=&session_id=s-ctx"),
        "{request}"
    );
    let window = session(&world).join("window-0");
    assert!(
        std::fs::read_to_string(window.join("conventions-delivered"))
            .unwrap()
            .starts_with("k1 ")
    );
    assert!(std::fs::read_to_string(window.join("knowledge-whole"))
        .unwrap()
        .contains(" 0123456789abcdef fqn/a"));
    assert_eq!(
        std::fs::read_dir(session(&world).join("render-outbox"))
            .unwrap()
            .count(),
        1
    );
}

#[test]
fn a_file_git_will_not_read_costs_the_branch_and_says_why_in_git_s_words() {
    let (url, asked) = council(200, render("Rule A."));
    let world = world(&url);
    let said: Value = serde_json::from_str(&ask(&world, "src/a.py", "toolu_1")).unwrap();
    assert_eq!(
        said["hookSpecificOutput"]["additionalContext"], "Rule A.",
        "the context still arrives"
    );
    let request = asked.lock().unwrap().join("\n");
    assert!(
        request.contains("&branch=&"),
        "no branch is sent: {request:.200}"
    );
    let log = std::fs::read_to_string(world.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap();
    let line = log
        .lines()
        .find(|l| l.contains("branch not measured:"))
        .expect("the refusal is logged");
    assert!(
        line.contains("not a git repository"),
        "in git's own words: {line}"
    );
}

#[test]
fn the_same_file_inside_the_minute_is_not_asked_again() {
    let (url, asked) = council(200, render("Rule A."));
    let world = world(&url);
    ask(&world, "src/a.py", "toolu_1");
    let again = ask(&world, "src/a.py", "toolu_2");
    assert_eq!(again, "");
    assert_eq!(outcome(&world, "toolu_2"), ["recent", "", "src/a.py", ""]);
    assert_eq!(asked.lock().unwrap().len(), 1, "asked once");
}

#[test]
fn a_large_render_is_parked_whole_for_the_drain() {
    let text = "x".repeat(9000);
    let (url, _) = council(200, render(&text));
    let world = world(&url);
    let said: Value = serde_json::from_str(&ask(&world, "src/a.py", "toolu_1")).unwrap();
    let stand_in = said["hookSpecificOutput"]["additionalContext"]
        .as_str()
        .unwrap();
    assert!(
        stand_in.contains("is 9000 characters") && stand_in.contains("queued WHOLE"),
        "{stand_in}"
    );
    let got = outcome(&world, "toolu_1");
    assert_eq!(
        (got[0].as_str(), got[3].as_str()),
        ("queued", "9000 characters")
    );
    assert_parked_with_its_ledger(&world, &got[1], &text);
}

/// The text parked whole as `item`, its ledger beside it under a name the drain's glob skips, and
/// nothing committed: parked is not delivered, and whoever hands it over commits it.
fn assert_parked_with_its_ledger(world: &World, item: &str, text: &str) {
    let queue = session(world).join("pending-delivery");
    assert_eq!(
        std::fs::read_to_string(queue.join(item)).unwrap(),
        format!("{text}\n")
    );
    assert!(
        queue.join(format!(".reg-{item}")).is_file(),
        "the rule ledger travels with the text"
    );
    assert!(
        !session(world)
            .join("window-0/conventions-delivered")
            .exists(),
        "nothing committed yet"
    );
}

#[test]
fn a_subagent_s_delivery_is_committed_to_its_own_window() {
    let (url, _) = council(200, render("Rule A."));
    let world = world(&url);
    let mut payload: Value = serde_json::from_str(&payload(
        &world,
        &world.project.join("src/a.py").display().to_string(),
        "toolu_s",
    ))
    .unwrap();
    payload["agent_id"] = Value::from("ad4cfebcf6309a7d0");
    world
        .sandbox
        .hook(&["--agent", "claude-code", "context"], &payload.to_string());
    let agent = session(&world).join("agents/ad4cfebcf6309a7d0");
    assert!(
        agent.join("window-0/conventions-delivered").is_file(),
        "the reader's own window"
    );
    assert!(
        !session(&world)
            .join("window-0/conventions-delivered")
            .exists(),
        "not its parent's"
    );
    assert!(
        !session(&world).join("conventions-delivered").exists(),
        "not the session's"
    );
}

#[test]
fn a_failed_read_is_told_and_recorded() {
    for (status, body, detail) in [
        (
            503,
            "{}".to_owned(),
            "the Council MCP server answered HTTP 503",
        ),
        (
            200,
            "{}".to_owned(),
            "the Council MCP server answered something that is not a render",
        ),
    ] {
        let (url, _) = council(status, body);
        let world = world(&url);
        let said = ask(&world, "src/a.py", "toolu_1");
        assert!(
            said.contains("AI Council UNAVAILABLE — Read context for src/a.py"),
            "{said}"
        );
        assert_eq!(
            outcome(&world, "toolu_1"),
            ["failed", "", "src/a.py", detail]
        );
    }
}

#[test]
fn a_spent_session_total_is_said_once_and_withholds() {
    let body = json!({"text": "", "convention_keys": [], "knowledge_shown": [], "receipt": "", "session_spent": true});
    let (url, _) = council(200, body.to_string());
    let world = world(&url);
    let said: Value = serde_json::from_str(&ask(&world, "src/a.py", "toolu_1")).unwrap();
    assert!(said["hookSpecificOutput"]["additionalContext"]
        .as_str()
        .unwrap()
        .contains("context-delivery total"));
    assert_eq!(outcome(&world, "toolu_1"), ["withheld", "", "src/a.py", ""]);
}

#[test]
fn a_render_with_nothing_to_say_says_nothing() {
    let (url, _) = council(200, render(""));
    let world = world(&url);
    assert_eq!(ask(&world, "src/a.py", "toolu_1"), "");
    assert_eq!(outcome(&world, "toolu_1"), ["empty", "", "src/a.py", ""]);
}

#[test]
fn without_a_key_council_is_not_asked() {
    let (url, asked) = council(200, render("Rule A."));
    let mut world = world(&url);
    world.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    assert_eq!(ask(&world, "src/a.py", "toolu_1"), "");
    assert_eq!(
        outcome(&world, "toolu_1"),
        [
            "failed",
            "",
            "src/a.py",
            "this machine holds no Council API token"
        ]
    );
    assert!(asked.lock().unwrap().is_empty());
}

#[test]
fn plan_work_and_a_missing_project_ask_nothing() {
    let (url, asked) = council(200, render("Rule A."));
    let world = world(&url);
    let plan = world.sandbox.path().join("home/.claude/plans/p.md");
    std::fs::create_dir_all(plan.parent().unwrap()).unwrap();
    std::fs::write(&plan, "plan").unwrap();
    assert_eq!(ask(&world, &plan.display().to_string(), "toolu_1"), "");
    assert_eq!(outcome(&world, "toolu_1"), ["none", "", "", ""]);
    let mut lost = world;
    lost.sandbox
        .set("AI_COUNCIL_PROJECT_NAME", "no-such-project");
    lost.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    assert_eq!(ask(&lost, "src/a.py", "toolu_2"), "");
    assert_eq!(outcome(&lost, "toolu_2"), ["none", "", "", ""]);
    assert!(asked.lock().unwrap().is_empty());
}

#[test]
fn the_dialog_that_spawned_the_agent_is_named_only_when_its_name_is_plain() {
    let (url, asked) = council(200, render("Rule A."));
    let mut world = world(&url);
    world
        .sandbox
        .set("AI_COUNCIL_SPAWNER_SESSION_ID", "ws-42.a_b");
    ask(&world, "src/a.py", "toolu_1");
    world
        .sandbox
        .set("AI_COUNCIL_SPAWNER_SESSION_ID", "ws 42;rm");
    ask(&world, "src/b.py", "toolu_2");
    let requests = asked.lock().unwrap().join("\n");
    assert!(
        requests.contains("&spawner_session=ws-42.a_b"),
        "{requests}"
    );
    assert!(
        !requests.contains("rm"),
        "a name that is not plain is not sent: {requests}"
    );
    assert_eq!(
        requests.matches("&spawner_session=&").count(),
        1,
        "the second is sent empty: {requests}"
    );
}
