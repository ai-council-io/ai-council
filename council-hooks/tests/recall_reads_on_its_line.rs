//! `recall-trigger` asks the base from the line the session's tree is on (ADR-233, BR-4.5b): the
//! `knowledge-similar` question carries the tree's `branch` and its `base` —
//! `merge-base(HEAD, <Council's default branch>)` — measured as the context hook measures them, so a
//! recollection never names an entry of a branch the session cannot see. Real repositories, a clone
//! with an `origin`, Copilot's own recorded session (`tests/transcripts/copilot-cli/events-said.jsonl`,
//! where the agent says the term five times before `call_1`), a stand-in Council that records what it
//! was asked.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::{json, Value};
use support::council::Council;
use support::Sandbox;

const RECORD: &str = include_str!("transcripts/copilot-cli/events-said.jsonl");
const BEFORE_BASH: &str = include_str!("payloads/copilot-cli/before-bash.json");
const SESSION: &str = "00000000-0000-4000-8000-000000000233";
const PROJECT: &str = "p-1";
const AT_CALL_1: usize = 24;

fn git(at: &Path, args: &[&str]) -> String {
    let done = Command::new("git")
        .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
        .arg(at)
        .args(args)
        .env_remove("GIT_DIR")
        .env_remove("GIT_WORK_TREE")
        .env_remove("GIT_INDEX_FILE")
        .output()
        .unwrap();
    assert!(done.status.success(), "git {args:?} in {at:?}: {done:?}");
    String::from_utf8_lossy(&done.stdout).trim().to_owned()
}

fn commit(at: &Path, file: &str) -> String {
    fs::write(at.join(file), file).unwrap();
    git(at, &["add", "."]);
    git(at, &["commit", "-q", "-m", file]);
    git(at, &["rev-parse", "HEAD"])
}

/// `upstream` with `main`, and `proj`, its clone on `feat/recall` with one commit of its own; `main`
/// moved on upstream afterwards and was fetched. Returns the clone, the upstream's address and the
/// commit `feat/recall` left `main` at.
fn clone_on_a_branch(root: &Path) -> (PathBuf, String, String) {
    let upstream = root.join("upstream");
    fs::create_dir_all(&upstream).unwrap();
    git(&upstream, &["init", "-q", "-b", "main"]);
    let shared = commit(&upstream, "shared.txt");
    let proj = root.join("proj");
    let address = upstream.display().to_string();
    git(root, &["clone", "-q", &address, "proj"]);
    git(&proj, &["checkout", "-q", "-b", "feat/recall"]);
    let head = commit(&proj, "own.txt");
    let main_after = commit(&upstream, "later.txt");
    git(&proj, &["fetch", "-q", "origin"]);
    assert_ne!(shared, head, "control: HEAD is not the base");
    assert_ne!(shared, main_after, "control: nor origin's tip");
    (proj, address, shared)
}

struct Stand {
    sandbox: Sandbox,
    council: Council,
    checkout: PathBuf,
}

/// A Council whose one repository is `address` with default `main`, and whose base answers every
/// term with an entry.
fn council(address: &str) -> (Council, String) {
    let similar = json!({"results": [{"title": "Settlement ledger probe", "fqn":
        format!("{PROJECT}::knowledge/note/5e771e7e5e771e7e5e771e7e5e771e7e")}]})
    .to_string();
    let project = json!({"id": PROJECT, "repositories": [
        {"name": "proj", "canonical_url": address, "default_branch": "main"}]})
    .to_string();
    let route = format!("GET /api/v1/projects/{PROJECT}/knowledge-similar");
    Council::serve(&[
        (&route, &similar),
        (&format!("GET /api/v1/projects/{PROJECT} "), &project),
    ])
}

/// Copilot's session record as it stood at `call_1`, under the sandbox's home.
fn record(sandbox: &Sandbox) {
    let record = Path::new(&sandbox.var("HOME"))
        .join(".copilot/session-state")
        .join(SESSION)
        .join("events.jsonl");
    fs::create_dir_all(record.parent().unwrap()).unwrap();
    let kept: Vec<&str> = RECORD.lines().take(AT_CALL_1).collect();
    fs::write(record, format!("{}\n", kept.join("\n"))).unwrap();
}

/// `council(address)` knowing `checkout` as `PROJECT`, and the session's record.
fn stand(mut sandbox: Sandbox, checkout: PathBuf, address: &str) -> Stand {
    let (council, url) = council(address);
    for (name, value) in [
        ("AI_COUNCIL_URL", url.clone()),
        ("AI_COUNCIL_MCP_URL", format!("{url}/mcp")),
        ("AI_COUNCIL_API_TOKEN", "aic_test".to_owned()),
        ("AI_COUNCIL_RETRIES", "0".to_owned()),
    ] {
        sandbox.set(name, &value);
    }
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let name = checkout.file_name().unwrap().to_string_lossy().into_owned();
    let cache = council_hooks::project::resolution_file(&root, &checkout, &name);
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(&cache, PROJECT).unwrap();
    record(&sandbox);
    Stand {
        sandbox,
        council,
        checkout,
    }
}

impl Stand {
    /// The query of the one `knowledge-similar` question the hook asked on Copilot's `call_1`.
    fn asked(&self) -> String {
        let mut payload: Value = serde_json::from_str(BEFORE_BASH).unwrap();
        payload["session_id"] = json!(SESSION);
        payload["cwd"] = json!(self.checkout.display().to_string());
        payload["tool_use_id"] = json!("call_1");
        payload["tool_input"] = json!({"command": "echo two"});
        let output = self.sandbox.hook(
            &["--agent", "copilot-cli", "recall-trigger"],
            &payload.to_string(),
        );
        assert_eq!(output.status.code(), Some(0), "{output:?}");
        let asked = self
            .council
            .wait_for(&format!("GET /api/v1/projects/{PROJECT}/knowledge-similar"))
            .expect("the base was asked");
        asked
            .line
            .split_whitespace()
            .nth(1)
            .unwrap_or("")
            .to_owned()
    }
}

/// The value of `name` in `query`, None when the query does not carry it.
fn param<'a>(query: &'a str, name: &str) -> Option<&'a str> {
    let prefix = format!("{name}=");
    query
        .split(['?', '&'])
        .find_map(|pair| pair.strip_prefix(prefix.as_str()))
}

#[test]
fn the_question_carries_the_tree_s_branch_and_base() {
    let sandbox = Sandbox::new();
    let (proj, address, shared) = clone_on_a_branch(sandbox.path());
    let query = stand(sandbox, proj, &address).asked();
    assert_eq!(param(&query, "branch"), Some("feat/recall"), "{query}");
    assert_eq!(param(&query, "base"), Some(shared.as_str()), "{query}");
}

#[test]
fn a_session_outside_any_tree_states_no_line() {
    let sandbox = Sandbox::new();
    let plain = sandbox.path().join("plain");
    fs::create_dir_all(&plain).unwrap();
    let query = stand(sandbox, plain, "/nowhere").asked();
    assert_eq!(param(&query, "branch").unwrap_or(""), "", "{query}");
    assert_eq!(param(&query, "base").unwrap_or(""), "", "{query}");
    assert!(
        param(&query, "q").is_some(),
        "control: the question itself was asked: {query}"
    );
}
