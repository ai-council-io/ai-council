//! `reanalyze` run as Claude Code runs it, on payloads recorded from Claude Code (`after-write.json`,
//! `after-edit.json`, `after-bash.json`, from the parity corpus): the hook records the written file —
//! by a write tool, or by a shell command whose text names it — in the project's
//! changed-file list that `finish_analysis.sh` reads, and a detached copy of itself asks a stand-in
//! Council to re-analyse that one file — once inside the dedup window, never for an excluded path.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::Duration;

use serde_json::{json, Value};
use support::council::Council;
use support::Sandbox;

const WRITE: &str = include_str!("payloads/claude-code/after-write.json");
const EDIT: &str = include_str!("payloads/claude-code/after-edit.json");
const BASH: &str = include_str!("payloads/claude-code/after-bash.json");
const ROUTES: &[(&str, &str)] = &[(
    "GET /mcp/hooks/project",
    r#"{"project_id": "p-1", "matched_by": "name"}"#,
)];
const POST: &str = "POST /api/v1/projects/p-1/reanalyze-file ";

/// The recorded payload with its session directory moved into the sandbox: `<sandbox>/work`.
fn payload(recorded: &str, sandbox: &Sandbox, file: &str) -> String {
    let work = sandbox.path().join("work");
    let mut doc: Value = serde_json::from_str(recorded).unwrap();
    doc["cwd"] = json!(work);
    doc["tool_input"]["file_path"] = json!(file.replace("/work", work.to_str().unwrap()));
    doc.to_string()
}

fn sandbox_for(url: &str) -> Sandbox {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    let work = sandbox.path().join("work");
    fs::create_dir_all(work.join("src")).unwrap();
    sandbox.set("CLAUDE_PROJECT_DIR", work.to_str().unwrap());
    sandbox
}

fn changed_list(sandbox: &Sandbox) -> PathBuf {
    Path::new(&sandbox.var("AI_COUNCIL_STATE_ROOT")).join("_projects/changed-p-1")
}

fn run(sandbox: &Sandbox, stdin: &str) {
    let done = sandbox.hook(&["--agent", "claude-code", "reanalyze"], stdin);
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    assert!(
        done.stdout.is_empty(),
        "a fire-and-forget hook prints nothing"
    );
}

#[test]
fn a_written_file_is_listed_and_re_analysed_from_a_detached_copy() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    run(&sandbox, &payload(WRITE, &sandbox, "/work/src/app.py"));
    let asked = council
        .wait_for(POST)
        .expect("the file was sent for re-analysis");
    assert_eq!(asked.auth, "Bearer aic_test");
    let body: Value = serde_json::from_str(&asked.body).unwrap();
    assert_eq!(body, json!({"file_path": "src/app.py"}));
    let listed = fs::read_to_string(changed_list(&sandbox)).unwrap();
    assert_eq!(listed, "src/app.py\n");
}

#[test]
fn a_second_write_inside_the_window_is_listed_and_not_sent_again() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    run(&sandbox, &payload(WRITE, &sandbox, "/work/src/app.py"));
    council.wait_for(POST).expect("the first write was sent");
    run(&sandbox, &payload(EDIT, &sandbox, "/work/src/app.py"));
    thread::sleep(Duration::from_millis(500));
    let sent = council
        .asked()
        .iter()
        .filter(|a| a.line.starts_with(POST))
        .count();
    assert_eq!(
        sent, 1,
        "inside the dedup window the file is not sent twice"
    );
    let listed = fs::read_to_string(changed_list(&sandbox)).unwrap();
    assert_eq!(
        listed, "src/app.py\nsrc/app.py\n",
        "the list records every write"
    );
}

#[test]
fn an_excluded_path_and_a_switched_off_hook_send_nothing_and_list_nothing() {
    let (council, url) = Council::serve(ROUTES);
    let mut sandbox = sandbox_for(&url);
    run(
        &sandbox,
        &payload(WRITE, &sandbox, "/work/node_modules/x/index.js"),
    );
    sandbox.set("AI_COUNCIL_REANALYZE_ENABLED", "false");
    run(&sandbox, &payload(WRITE, &sandbox, "/work/src/app.py"));
    thread::sleep(Duration::from_millis(500));
    assert!(
        council.asked().iter().all(|a| !a.line.starts_with(POST)),
        "{:?}",
        council.asked()
    );
    assert!(!changed_list(&sandbox).exists());
}

#[test]
fn a_file_in_no_git_tree_outside_the_project_is_not_re_analysed() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    let elsewhere = sandbox.path().join("elsewhere/notes.md");
    let mut doc: Value = serde_json::from_str(&payload(WRITE, &sandbox, "/work/x")).unwrap();
    doc["tool_input"]["file_path"] = json!(elsewhere);
    run(&sandbox, &doc.to_string());
    thread::sleep(Duration::from_millis(500));
    assert!(
        council.asked().iter().all(|a| !a.line.starts_with(POST)),
        "{:?}",
        council.asked()
    );
}

fn git(at: &Path, args: &[&str]) {
    let done = std::process::Command::new("git")
        .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
        .arg(at)
        .args(args)
        .output()
        .unwrap();
    assert!(done.status.success(), "git {args:?}");
}

/// The project directory as a repository with `origin`, and a clone of it beside, its `origin`
/// spelt the other way.
fn clone_beside_the_project(sandbox: &Sandbox) -> PathBuf {
    let work = sandbox.path().join("work");
    fs::write(work.join("src/app.py"), "a = 1\n").unwrap();
    git(&work, &["init", "-q", "-b", "main"]);
    git(&work, &["add", "."]);
    git(&work, &["commit", "-q", "-m", "first"]);
    let origin = "https://example.com/team/app.git";
    git(&work, &["remote", "add", "origin", origin]);
    git(
        sandbox.path(),
        &["clone", "-q", work.to_str().unwrap(), "clone"],
    );
    let clone = sandbox.path().join("clone");
    let other = "git@example.com:team/app";
    git(&clone, &["remote", "set-url", "origin", other]);
    clone
}

#[test]
fn a_file_in_another_clone_of_the_project_is_sent_from_its_repository_s_root() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    let file = clone_beside_the_project(&sandbox).join("src/new.py");
    let mut doc: Value = serde_json::from_str(&payload(WRITE, &sandbox, "/work/x")).unwrap();
    doc["tool_input"]["file_path"] = json!(file);
    run(&sandbox, &doc.to_string());
    let asked = council.wait_for(POST).expect("the clone's file was sent");
    let body: Value = serde_json::from_str(&asked.body).unwrap();
    assert_eq!(body, json!({"file_path": "src/new.py"}));
}

#[test]
fn a_write_that_names_no_path_sends_nothing_and_lists_nothing() {
    // opencode 2.3.2 hands `tool.execute.after` a failed write with no `path` at all (recorded
    // 2026-11-23); an empty path is no file of the project.
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    run(&sandbox, &payload(WRITE, &sandbox, ""));
    thread::sleep(Duration::from_millis(500));
    assert!(
        council.asked().iter().all(|a| !a.line.starts_with(POST)),
        "{:?}",
        council.asked()
    );
    assert!(!changed_list(&sandbox).exists());
}

/// The recorded Bash payload (`after-bash.json`) with its directory moved into the sandbox and its
/// command replaced: the shape is Claude Code's, the command is the case under test.
fn shell_payload(sandbox: &Sandbox, command: &str) -> String {
    let work = sandbox.path().join("work");
    let mut doc: Value = serde_json::from_str(BASH).unwrap();
    doc["cwd"] = json!(work);
    doc["tool_input"]["command"] = json!(command);
    doc.to_string()
}

#[test]
fn a_file_a_shell_command_wrote_is_listed_and_re_analysed() {
    // The defect 7bbcb4a5: a module written with a heredoc never reached the graph, because only a
    // write tool named its path. The hook runs after the command, so the file is there.
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    let work = sandbox.path().join("work");
    fs::write(work.join("src/gen.py"), "x = 1\n").unwrap();
    run(
        &sandbox,
        &shell_payload(&sandbox, "cat > src/gen.py <<'EOF'\nx = 1\nEOF"),
    );
    let asked = council
        .wait_for(POST)
        .expect("the file the command wrote was sent for re-analysis");
    let body: Value = serde_json::from_str(&asked.body).unwrap();
    assert_eq!(body, json!({"file_path": "src/gen.py"}));
    let listed = fs::read_to_string(changed_list(&sandbox)).unwrap();
    assert_eq!(listed, "src/gen.py\n");
}

#[test]
fn a_shell_command_that_only_reads_sends_nothing_and_lists_nothing() {
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    let work = sandbox.path().join("work");
    fs::write(work.join("src/app.py"), "x = 1\n").unwrap();
    run(
        &sandbox,
        &shell_payload(&sandbox, "cat src/app.py | grep x > /dev/null"),
    );
    thread::sleep(Duration::from_millis(500));
    assert!(
        council.asked().iter().all(|a| !a.line.starts_with(POST)),
        "{:?}",
        council.asked()
    );
    assert!(!changed_list(&sandbox).exists());
}

#[test]
fn a_shell_command_whose_file_is_not_there_sends_nothing_and_lists_nothing() {
    // A redirect into a file the command did not leave behind (it failed, or removed it after)
    // names no file of the project.
    let (council, url) = Council::serve(ROUTES);
    let sandbox = sandbox_for(&url);
    run(
        &sandbox,
        &shell_payload(&sandbox, "echo x > src/gone.py && rm src/gone.py"),
    );
    thread::sleep(Duration::from_millis(500));
    assert!(
        council.asked().iter().all(|a| !a.line.starts_with(POST)),
        "{:?}",
        council.asked()
    );
    assert!(!changed_list(&sandbox).exists());
}

#[test]
fn an_agent_that_starts_its_hook_elsewhere_is_placed_by_the_session_s_own_directory() {
    // Antigravity 1.5.14 runs its hooks from a directory of its own and names the session's in the
    // payload's `cwd` (recorded, `payloads/antigravity/after-write.json`); no CLAUDE_PROJECT_DIR.
    let (council, url) = Council::serve(ROUTES);
    let mut sandbox = sandbox_for(&url);
    sandbox.set("CLAUDE_PROJECT_DIR", "");
    let work = sandbox.path().join("work");
    let recorded = include_str!("payloads/antigravity/after-write.json");
    let mut doc: Value = serde_json::from_str(recorded).unwrap();
    doc["cwd"] = json!(work);
    doc["toolCall"]["args"]["Path"] = json!(work.join("src/notes.md"));
    let done = sandbox.hook(&["--agent", "antigravity", "reanalyze"], &doc.to_string());
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    let asked = council
        .wait_for(POST)
        .expect("the file was sent for re-analysis");
    let body: Value = serde_json::from_str(&asked.body).unwrap();
    assert_eq!(body, json!({"file_path": "src/notes.md"}));
}
