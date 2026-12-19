//! `council-hooks completion-check` — the completion checklist held at the end of a turn once a
//! session, as `completion-check.sh` held it: the part meant for the agent alone queued for the next
//! tool call where a drain hands it over, the whole checklist in the reason elsewhere, an uncollected
//! tail rescued, a miss told to the agent once and to the person every time, and each agent's own
//! form of a held turn.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::{json, Value};
use support::council::Council;
use support::{report_edit, stdout, Sandbox};

const CHECKLIST: &str = "## Done?\n- [ ] tests\n<!--AGENT-ONLY-->\nRule bodies here.";

struct World {
    sandbox: Sandbox,
    council: Council,
    project: PathBuf,
}

fn world() -> World {
    let (council, url) = Council::serve(&[("POST /mcp/hooks/completion-check", CHECKLIST)]);
    world_at(council, &url, &format!("{url}/mcp"))
}

fn world_at(council: Council, url: &str, mcp: &str) -> World {
    let mut sandbox = Sandbox::new();
    let project = sandbox.path().join("proj");
    changed_tree(&project);
    for (name, value) in [
        ("AI_COUNCIL_URL", url.to_owned()),
        ("AI_COUNCIL_MCP_URL", mcp.to_owned()),
        ("AI_COUNCIL_API_TOKEN", "aic_test".to_owned()),
        ("AI_COUNCIL_RETRIES", "0".to_owned()),
        ("CLAUDE_PROJECT_DIR", project.display().to_string()),
    ] {
        sandbox.set(name, &value);
    }
    let cache = council_hooks::project::resolution_file(&root(&sandbox), &project, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(cache, "p-1").unwrap();
    report_edit(&sandbox, &project, "s-1", "a.py");
    World {
        sandbox,
        council,
        project,
    }
}

fn git(dir: &Path, args: &[&str]) {
    let ok = Command::new("git")
        .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
        .arg(dir)
        .args(args)
        .output()
        .unwrap()
        .status
        .success();
    assert!(ok, "git {args:?}");
}

/// A repository with one committed file changed since.
fn changed_tree(dir: &Path) {
    fs::create_dir_all(dir).unwrap();
    git(dir, &["init", "-q"]);
    fs::write(dir.join("a.py"), "x = 1\n").unwrap();
    git(dir, &["add", "a.py"]);
    git(dir, &["commit", "-qm", "one"]);
    fs::write(dir.join("a.py"), "x = 2\n").unwrap();
}

/// The tree committed and clean again, so a test's own changes are the only ones.
fn committed(dir: &Path) {
    fs::write(dir.join("a.py"), "x = 1\n").unwrap();
    git(dir, &["add", "-A"]);
    git(dir, &["commit", "-qm", "clean", "--allow-empty"]);
}

/// The body the completion checklist was asked for, if it was.
fn checklist_asked(world: &World) -> Option<Value> {
    let asked = world.council.asked();
    let fetch = asked
        .iter()
        .find(|a| a.line.starts_with("POST /mcp/hooks/completion-check"))?;
    serde_json::from_str(&fetch.body).ok()
}

fn root(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"))
}

fn stop(session: &str, held_before: bool) -> String {
    json!({"session_id": session, "hook_event_name": "Stop", "stop_hook_active": held_before,
           "transcript_path": "/nonexistent.jsonl", "cwd": "/"})
    .to_string()
}

fn answer(out: &std::process::Output) -> Value {
    serde_json::from_str(stdout(out).trim()).unwrap_or(Value::Null)
}

impl World {
    fn run(&self, agent: &str, payload: &str) -> Value {
        let out = self
            .sandbox
            .hook(&["--agent", agent, "completion-check"], payload);
        assert_eq!(out.status.code(), Some(0));
        answer(&out)
    }

    fn queue(&self, session: &str) -> PathBuf {
        root(&self.sandbox).join(session).join("pending-delivery")
    }

    fn fetches(&self) -> usize {
        let asked = self.council.asked();
        let lines = asked.iter().map(|a| &a.line);
        lines
            .filter(|l| l.starts_with("POST /mcp/hooks/completion-check"))
            .count()
    }
}

/// The hook told Council's telemetry that the checkpoint was delivered.
fn reported_delivered(world: &World) -> bool {
    world.council.asked().iter().any(|a| {
        a.line.starts_with("POST /api/v1/telemetry/hook-events")
            && a.body.contains("\"outcome\":\"delivered\"")
    })
}

#[test]
fn the_end_of_a_turn_is_held_once_and_the_agent_s_part_is_queued() {
    let world = world();
    let held = world.run("claude-code", &stop("s-1", false));
    assert_eq!(held["decision"], "block");
    let reason = held["reason"].as_str().unwrap();
    assert!(reason.starts_with("AI Council completion checkpoint (delivered automatically on stop"));
    assert!(reason.contains("- [ ] tests"));
    assert!(!reason.contains("Rule bodies here."), "{reason}");
    assert!(reason.contains("The rest of it (17 characters"), "{reason}");
    let queued = fs::read_to_string(world.queue("s-1").join("checkpoint")).unwrap();
    assert!(queued.ends_with("\n\nRule bodies here."));
    let asked = world.council.asked();
    let fetch = asked
        .iter()
        .find(|a| a.line.contains("completion-check"))
        .unwrap();
    let sent: Value = serde_json::from_str(&fetch.body).unwrap();
    assert_eq!(sent["project"], "p-1");
    assert_eq!(sent["edited_files"], json!(["a.py"]));
    assert_eq!(sent["rulebook_in_window"], false);
    assert_eq!(
        sent["window"],
        Value::Null,
        "a window handed no rule has no record"
    );
    assert!(reported_delivered(&world));
    fs::remove_file(world.queue("s-1").join("checkpoint")).unwrap();
    assert_eq!(world.run("claude-code", &stop("s-1", false)), Value::Null);
    assert_eq!(world.fetches(), 1, "once a session");
}

#[test]
fn a_turn_end_that_follows_a_held_one_is_not_held_again() {
    let world = world();
    assert_eq!(world.run("claude-code", &stop("s-1", true)), Value::Null);
    assert_eq!(world.fetches(), 0);
}

#[test]
fn a_queued_part_nobody_collected_is_held_on_the_next_turn_end() {
    let world = world();
    world.run("claude-code", &stop("s-1", false));
    let held = world.run("claude-code", &stop("s-1", false));
    let reason = held["reason"].as_str().unwrap();
    assert!(reason.starts_with("The remainder of the completion checkpoint was queued"));
    assert!(reason.ends_with("the part meant for you alone:\n\nRule bodies here."));
    assert!(!world.queue("s-1").join("checkpoint").exists());
    assert_eq!(world.fetches(), 1);
}

#[test]
fn without_a_drain_the_whole_checklist_is_the_reason() {
    let world = world();
    let held = world.run("codex", &stop("s-1", false));
    let reason = held["reason"].as_str().unwrap();
    assert!(
        reason.contains("- [ ] tests\n\nRule bodies here."),
        "{reason}"
    );
    assert!(!reason.contains("INCOMPLETE"));
    assert!(!world.queue("s-1").join("checkpoint").exists());
}

#[test]
fn a_read_only_session_is_not_held_by_another_sessions_edit() {
    let world = world();
    let read = json!({
        "hook_event_name": "PostToolUse", "session_id": "reader", "cwd": world.project,
        "tool_name": "Bash", "tool_input": {"command": "cat a.py"}
    });
    let out = world.sandbox.hook(
        &["--agent", "claude-code", "agent-telemetry"],
        &read.to_string(),
    );
    assert!(out.status.success());
    assert_eq!(
        world.run("claude-code", &stop("reader", false)),
        Value::Null
    );
    assert_eq!(world.fetches(), 0);
    assert!(!world.queue("reader").join("checkpoint").exists());
    assert_eq!(
        world.run("claude-code", &stop("s-1", false))["decision"],
        "block"
    );
    assert_eq!(
        checklist_asked(&world).unwrap()["edited_files"],
        json!(["a.py"])
    );
}

fn codex_patch_event(world: &World) -> String {
    let cwd = world.project.join("sub");
    fs::create_dir_all(&cwd).unwrap();
    let path = "résumé.py";
    fs::write(cwd.join(path), "x = 1\n").unwrap();
    git(&world.project, &["add", "--", "sub/résumé.py"]);
    git(
        &world.project,
        &["commit", "-qm", "add the file the session will edit"],
    );
    fs::write(cwd.join(path), "x = 2\n").unwrap();
    fs::File::options()
        .write(true)
        .open(cwd.join(path))
        .unwrap()
        .set_modified(std::time::UNIX_EPOCH)
        .unwrap();
    for i in 0..25 {
        fs::write(world.project.join(format!("foreign-{i}.py")), "x = 3\n").unwrap();
    }
    json!({
        "hook_event_name": "PostToolUse", "session_id": "codex-writer", "cwd": cwd,
        "tool_name": "apply_patch",
        "tool_input": {"command": "*** Begin Patch\n*** Update File: résumé.py\n@@\n-x = 1\n+x = 2\n*** End Patch"}
    })
    .to_string()
}

#[test]
fn codex_sends_its_patch_path_even_when_newer_foreign_files_fill_the_tree() {
    let world = world();
    let event = codex_patch_event(&world);
    let out = world
        .sandbox
        .hook(&["--agent", "codex", "agent-telemetry"], &event);
    assert!(out.status.success());
    assert_eq!(
        world.run("codex", &stop("codex-writer", false))["decision"],
        "block"
    );
    assert_eq!(
        checklist_asked(&world).unwrap()["edited_files"],
        json!(["sub/résumé.py"])
    );
}

#[test]
fn a_tree_without_changes_asks_nothing() {
    let world = world();
    fs::write(world.project.join("a.py"), "x = 1\n").unwrap();
    assert_eq!(world.run("claude-code", &stop("s-1", false)), Value::Null);
    assert_eq!(world.fetches(), 0);
}

/// The defect this hook was fixed for: a file the session CREATED is untracked, and `git diff HEAD`
/// does not name it — so the turn that most needed the checklist was the one that went without it.
#[test]
fn a_turn_that_created_a_file_is_held() {
    let world = world();
    committed(&world.project);
    fs::write(world.project.join("created.py"), "y = 2\n").unwrap();
    report_edit(&world.sandbox, &world.project, "s-1", "created.py");
    let held = world.run("claude-code", &stop("s-1", false));
    assert_eq!(held["decision"], "block", "{held}");
    let sent = checklist_asked(&world).expect("the checklist was asked for");
    assert_eq!(sent["edited_files"], json!(["created.py"]));
}

/// The other side: junk a session leaves in the tree is not work, and must not hold every turn.
#[test]
fn a_turn_that_only_left_junk_is_not_held() {
    let world = world();
    fs::write(world.project.join(".gitignore"), "*.log\n").unwrap();
    committed(&world.project);
    fs::write(world.project.join("scratch.log"), "noise\n").unwrap();
    fs::create_dir_all(world.project.join("node_modules")).unwrap();
    fs::write(world.project.join("node_modules/x.js"), "1\n").unwrap();
    fs::write(
        world.project.join("screenshot.png"),
        [
            0x89, b'P', b'N', b'G', 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d,
        ],
    )
    .unwrap();
    for path in ["scratch.log", "node_modules/x.js", "screenshot.png"] {
        report_edit(&world.sandbox, &world.project, "s-1", path);
    }
    assert_eq!(world.run("claude-code", &stop("s-1", false)), Value::Null);
    assert_eq!(world.fetches(), 0, "nothing to ask about");
}

#[test]
fn a_miss_is_told_to_the_person_each_time_and_to_the_agent_once() {
    let (council, url) = Council::serve(&[]);
    let world = world_at(council, &url, "http://127.0.0.1:1/mcp");
    let told = world.run("claude-code", &stop("s-1", false));
    let said = told["systemMessage"].as_str().unwrap();
    assert!(
        said.contains("not delivered — the server could not be reached."),
        "{said}"
    );
    let line = world.queue("s-1").join("checkpoint-missed");
    assert!(fs::read_to_string(&line)
        .unwrap()
        .contains("could not be fetched this turn"));
    fs::remove_file(&line).unwrap();
    assert!(world.run("claude-code", &stop("s-1", false))["systemMessage"].is_string());
    assert!(!line.exists(), "the agent is told once a session");
    let events = world.council.asked();
    assert!(
        events
            .iter()
            .any(|a| a.body.contains("\"outcome\":\"missed\"")
                && a.body.contains("\"curl_rc\":\"7\""))
    );
}

fn assert_agent_holds(world: &World, agent: &str, file: &str, key: &str, value: &str) {
    let body = payload(file, &world.project);
    let event: Value = serde_json::from_str(&body).unwrap();
    report_edit(
        &world.sandbox,
        &world.project,
        event["session_id"].as_str().unwrap(),
        "a.py",
    );
    let held = world.run(agent, &body);
    assert_eq!(held[key], value, "{agent}: {held}");
    assert!(
        held["reason"].as_str().unwrap().contains("- [ ] tests"),
        "{agent}"
    );
}

/// Each agent's own form of a held turn, from its recorded (Cursor: documented) turn-end payload.
#[test]
fn each_agent_holds_the_end_of_a_turn_in_its_own_form() {
    let world = world();
    for (agent, file, key, value) in [
        (
            "grok-build",
            "grok-build/stop-end-turn.json",
            "decision",
            "block",
        ),
        ("gemini-cli", "gemini-cli/turn-end.json", "decision", "deny"),
        ("qwen-code", "qwen-code/stop.json", "decision", "block"),
    ] {
        assert_agent_holds(&world, agent, file, key, value);
    }
    let body = payload("cursor/stop-completed.json", &world.project);
    let event: Value = serde_json::from_str(&body).unwrap();
    report_edit(
        &world.sandbox,
        &world.project,
        event["conversation_id"].as_str().unwrap(),
        "a.py",
    );
    let cursor = world.run("cursor", &body);
    assert!(cursor["followup_message"]
        .as_str()
        .unwrap()
        .contains("- [ ] tests"));
}

fn payload(file: &str, project: &Path) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(file);
    let mut value: Value = serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap();
    let dir = Value::from(project.display().to_string());
    for key in ["cwd", "workspaceRoot"] {
        if value.get(key).is_some() {
            value[key] = dir.clone();
        }
    }
    if value.get("workspace_roots").is_some() {
        value["workspace_roots"] = json!([dir]);
    }
    value.to_string()
}

/// The session's current changes are sent newest first.
#[test]
fn the_newest_change_comes_first() {
    let world = world();
    let older = world.project.join("a.py");
    fs::write(world.project.join("z.py"), "y = 1\n").unwrap();
    report_edit(&world.sandbox, &world.project, "s-1", "z.py");
    Command::new("git")
        .arg("-C")
        .arg(&world.project)
        .args(["add", "z.py"])
        .output()
        .unwrap();
    let hour_ago = std::time::SystemTime::now() - std::time::Duration::from_secs(3600);
    fs::File::options()
        .write(true)
        .open(&older)
        .unwrap()
        .set_modified(hour_ago)
        .unwrap();
    world.run("claude-code", &stop("s-1", false));
    let asked = world.council.asked();
    let fetch = asked
        .iter()
        .find(|a| a.line.contains("completion-check"))
        .unwrap();
    let sent: Value = serde_json::from_str(&fetch.body).unwrap();
    assert_eq!(
        sent["edited_files"],
        json!(["z.py", "a.py"]),
        "{}",
        fetch.body
    );
}

/// The window this Stop's reader holds, where the rulebook's marker and its record live.
fn window_of(world: &World, session: &str) -> PathBuf {
    council_hooks::window::window_dir(
        &root(&world.sandbox),
        session,
        "",
        support::claude_code("/nonexistent.jsonl"),
    )
    .unwrap()
}

fn sent_body(world: &World) -> Value {
    let asked = world.council.asked();
    let fetch = asked
        .iter()
        .find(|a| a.line.starts_with("POST /mcp/hooks/completion-check"))
        .expect("the checklist was asked for");
    serde_json::from_str(&fetch.body).unwrap()
}

#[test]
fn the_record_of_what_the_window_was_handed_is_sent_not_a_flag() {
    let world = world();
    let window = window_of(&world, "s-1");
    fs::write(window.join("rulebook-p-1"), "").unwrap();
    fs::write(
        window.join("rulebook-p-1.versions"),
        "p-1::convention/a\th-a\np-1::convention/b\th-b\n",
    )
    .unwrap();
    world.run("claude-code", &stop("s-1", false));
    let sent = sent_body(&world);
    assert_eq!(sent["rulebook_in_window"], true);
    assert_eq!(
        sent["window"],
        json!({"p-1::convention/a": "h-a", "p-1::convention/b": "h-b"})
    );
}

#[test]
fn a_rulebook_whose_record_is_gone_is_sent_as_one_without_a_record() {
    let world = world();
    fs::write(window_of(&world, "s-1").join("rulebook-p-1"), "").unwrap();
    world.run("claude-code", &stop("s-1", false));
    let sent = sent_body(&world);
    assert_eq!(sent["rulebook_in_window"], true);
    assert_eq!(sent["window"], Value::Null);
}

#[test]
fn before_the_rulebook_what_the_prompts_brought_is_the_record() {
    let world = world();
    fs::write(
        window_of(&world, "s-1").join("rulebook-p-1.by-prompt"),
        "p-1::convention/a\th-a\n",
    )
    .unwrap();
    world.run("claude-code", &stop("s-1", false));
    let sent = sent_body(&world);
    assert_eq!(sent["rulebook_in_window"], false);
    assert_eq!(sent["window"], json!({"p-1::convention/a": "h-a"}));
}
