//! The KB-first gate in Claude Code when the agent's shell stands in a subdirectory of the project.
//! Claude Code hands every hook the project's root as `CLAUDE_PROJECT_DIR` and the shell's own
//! directory as the payload's `cwd`; a relative path in a call is read from that `cwd`, as the shell
//! reads it, and the gate names the place it lands in — never `..`, never a folder of the root that
//! happens to share the name.
//!
//! The payload (`payloads/claude-code/before-bash-from-subdirectory.json`) and the knowledge call
//! (`transcripts/claude-code/asked-about-scripts.jsonl`, `brief_me_on("scripts/run-tests.sh")`) were
//! recorded by one Claude Code session on 2026-11-30 (HK-7.18), its paths replaced by `/work/…`. The
//! stand's folders are named so that no place but `scripts` occurs anywhere in that recorded line:
//! the gate finds a question by its place's name in the line.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::project;
use serde_json::{json, Value};
use support::{stdout, Sandbox};

const PHRASE: &str = "BLOCKED by the AI Council KB-first gate";
const PAYLOAD: &str = include_str!("payloads/claude-code/before-bash-from-subdirectory.json");
const ASKED_ABOUT_SCRIPTS: &str = include_str!("transcripts/claude-code/asked-about-scripts.jsonl");

struct Stand {
    sandbox: Sandbox,
    checkout: PathBuf,
    record: PathBuf,
}

/// A checkout known to Council from a cached resolution, Council's MCP server registered for Claude
/// Code as its installer writes it, and `CLAUDE_PROJECT_DIR` naming the checkout. `engine` is the
/// subdirectory the shell stands in; `tests` exists both at the root and inside `engine`.
fn stand() -> Stand {
    let mut sandbox = Sandbox::new();
    let checkout = sandbox.path().join("proj");
    for file in [
        "scripts/run-tests.sh",
        "engine/src/lib.rs",
        "engine/tests/gate.rs",
        "tests/unit/test_x.py",
    ] {
        fs::create_dir_all(checkout.join(file).parent().unwrap()).unwrap();
        fs::write(checkout.join(file), "x\n").unwrap();
    }
    fs::create_dir(checkout.join(".git")).unwrap();
    fs::create_dir_all(sandbox.path().join("elsewhere")).unwrap();
    fs::write(sandbox.path().join("elsewhere/notes.txt"), "x\n").unwrap();
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let cache = project::resolution_file(&root, &checkout, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(&cache, "p-gate").unwrap();
    let home = PathBuf::from(sandbox.var("HOME"));
    let registration =
        json!({"mcpServers": {"ai-council": {"type": "http", "url": "http://council.test/mcp"}}});
    fs::write(home.join(".claude.json"), registration.to_string()).unwrap();
    sandbox.set("CLAUDE_PROJECT_DIR", &checkout.display().to_string());
    let record = sandbox.path().join("record.jsonl");
    Stand {
        sandbox,
        checkout,
        record,
    }
}

/// The recorded payload, in the stand: the shell in `cwd`, the call `input` of tool `tool`.
fn payload(stand: &Stand, session: &str, cwd: &Path, tool: &str, input: Value) -> String {
    let mut payload: Value = serde_json::from_str(PAYLOAD).unwrap();
    payload["session_id"] = json!(session);
    payload["cwd"] = json!(cwd.display().to_string());
    payload["transcript_path"] = json!(stand.record.display().to_string());
    payload["tool_name"] = json!(tool);
    payload["tool_input"] = input;
    payload.to_string()
}

/// The gate's answer to `tool` with `input`, the shell in `cwd`, the agent's record holding `record`.
fn gate(stand: &Stand, record: &str, cwd: &Path, tool: &str, input: Value) -> String {
    fs::write(&stand.record, record).unwrap();
    let session = format!("s-{}", stand.sandbox.path().display()).replace('/', "-");
    let stdin = payload(stand, &session, cwd, tool, input);
    let output = stand
        .sandbox
        .hook(&["--agent", "claude-code", "kb-gate"], &stdin);
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    stdout(&output)
}

fn shell(stand: &Stand, record: &str, cwd: &Path, command: &str) -> String {
    gate(stand, record, cwd, "Bash", json!({ "command": command }))
}

fn reason(answer: &str) -> String {
    let out: Value = serde_json::from_str(answer.trim()).unwrap_or(Value::Null);
    let specific = &out["hookSpecificOutput"];
    assert_eq!(
        specific["permissionDecision"], "deny",
        "not a refusal: {answer}"
    );
    specific["permissionDecisionReason"]
        .as_str()
        .unwrap()
        .to_owned()
}

/// The command the session ran, as recorded: `../scripts/run-tests.sh` from a subdirectory.
fn recorded_command() -> String {
    let recorded: Value = serde_json::from_str(PAYLOAD).unwrap();
    recorded["tool_input"]["command"]
        .as_str()
        .unwrap()
        .to_owned()
}

#[test]
fn a_question_about_the_place_a_parent_relative_operand_lands_in_opens_it() {
    let stand = stand();
    let cwd = stand.checkout.join("engine");
    let answer = shell(&stand, ASKED_ABOUT_SCRIPTS, &cwd, &recorded_command());
    assert_eq!(answer, "", "{answer}");
}

#[test]
fn the_refusal_names_the_place_the_operand_lands_in_not_its_dots() {
    let stand = stand();
    let cwd = stand.checkout.join("engine");
    let why = reason(&shell(&stand, "", &cwd, &recorded_command()));
    assert!(why.contains(PHRASE), "{why}");
    assert!(why.contains("The gate opens for scripts once"), "{why}");
    assert!(!why.contains(" .. "), "{why}");
}

#[test]
fn a_relative_operand_is_read_from_the_shell_s_directory_not_the_root() {
    let stand = stand();
    let cwd = stand.checkout.join("engine");
    let why = reason(&shell(
        &stand,
        ASKED_ABOUT_SCRIPTS,
        &cwd,
        "sed -n 1,80p tests/gate.rs",
    ));
    assert!(
        why.contains("none of those questions named engine"),
        "{why}"
    );
    assert!(
        why.contains("brief_me_on(target=\"engine/tests/gate.rs\")"),
        "{why}"
    );
}

#[test]
fn an_operand_that_lands_outside_the_project_is_not_the_project_s() {
    let stand = stand();
    let cwd = stand.checkout.join("engine");
    let answer = shell(&stand, "", &cwd, "cat ../../elsewhere/notes.txt");
    assert_eq!(answer, "", "{answer}");
}

#[test]
fn a_cd_at_the_head_of_the_command_moves_where_its_operands_are_read() {
    let stand = stand();
    let why = reason(&shell(
        &stand,
        ASKED_ABOUT_SCRIPTS,
        &stand.checkout,
        "cd engine && grep -rn foo src",
    ));
    assert!(why.contains("brief_me_on(target=\"engine/src\")"), "{why}");
}

#[test]
fn a_file_tool_s_path_through_a_parent_is_the_place_it_lands_in() {
    let stand = stand();
    let path = stand.checkout.join("engine/../scripts/run-tests.sh");
    let input = json!({ "file_path": path.display().to_string() });
    let answer = gate(&stand, ASKED_ABOUT_SCRIPTS, &stand.checkout, "Read", input);
    assert_eq!(answer, "", "{answer}");
}

/// Control: from the root, a read of a place nobody asked about is refused under its own name, as
/// before this change.
#[test]
fn from_the_root_a_read_of_an_unasked_place_is_still_refused() {
    let stand = stand();
    let why = reason(&shell(
        &stand,
        ASKED_ABOUT_SCRIPTS,
        &stand.checkout,
        "cat engine/src/lib.rs",
    ));
    assert!(
        why.contains("none of those questions named engine"),
        "{why}"
    );
}

/// The recorded line, its one knowledge call asking about `target` instead.
fn asked_about(target: &str) -> String {
    let mut line: Value = serde_json::from_str(ASKED_ABOUT_SCRIPTS.trim()).unwrap();
    line["message"]["content"][0]["input"]["target"] = json!(target);
    format!("{line}\n")
}

/// The recorded line says much besides its question — the shell's `cwd`
/// (`/work/proj/council-hooks`), the branch (`stable`), the request's ids — and its question names
/// `scripts/run-tests.sh`. Only the question counts, and only a whole segment of a path in it.
#[test]
fn only_the_question_s_own_input_names_a_place_and_only_a_whole_segment_of_it() {
    let stand = stand();
    for place in ["tests/unit/test_x.py", "council-hooks/src/x.rs", "stable/x"] {
        let file = stand.checkout.join(place);
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(&file, "x\n").unwrap();
        let answer = shell(
            &stand,
            ASKED_ABOUT_SCRIPTS,
            &stand.checkout,
            &format!("cat {place}"),
        );
        let shown = place.split('/').next().unwrap();
        let why = reason(&answer);
        assert!(
            why.contains(&format!("none of those questions named {shown}")),
            "{place}: {why}"
        );
    }
    let answer = shell(
        &stand,
        ASKED_ABOUT_SCRIPTS,
        &stand.checkout,
        "cat scripts/run-tests.sh",
    );
    assert_eq!(
        answer, "",
        "control: the place the question names opens: {answer}"
    );
}

#[test]
fn a_question_about_a_folder_deeper_in_does_not_open_a_root_folder_of_its_name() {
    let stand = stand();
    let record = asked_about("engine/tests/gate.rs");
    let why = reason(&shell(
        &stand,
        &record,
        &stand.checkout,
        "cat tests/unit/test_x.py",
    ));
    assert!(why.contains("none of those questions named tests"), "{why}");
    let answer = shell(&stand, &record, &stand.checkout, "cat engine/src/lib.rs");
    assert_eq!(
        answer, "",
        "control: the folder the question starts at opens: {answer}"
    );
}

#[test]
fn a_question_naming_the_place_by_its_absolute_path_opens_it() {
    let stand = stand();
    let target = stand.checkout.join("scripts/run-tests.sh");
    let record = asked_about(&target.display().to_string());
    let answer = shell(&stand, &record, &stand.checkout, "cat scripts/run-tests.sh");
    assert_eq!(answer, "", "{answer}");
    let why = reason(&shell(
        &stand,
        &record,
        &stand.checkout,
        "cat engine/src/lib.rs",
    ));
    assert!(
        why.contains("none of those questions named engine"),
        "{why}"
    );
}

const GIT_READS: &[(&str, &str)] = &[
    (
        "git -C engine show :scripts/run-tests.sh",
        "scripts/run-tests.sh",
    ),
    ("git -C engine show HEAD:./src/lib.rs", "engine/src/lib.rs"),
    (
        "git -c core.pager=cat show HEAD:scripts/run-tests.sh",
        "scripts/run-tests.sh",
    ),
    (
        "git --git-dir .git show HEAD:scripts/run-tests.sh",
        "scripts/run-tests.sh",
    ),
    (
        "git --git-dir=.git --work-tree . show HEAD:scripts/run-tests.sh",
        "scripts/run-tests.sh",
    ),
    (
        "git cat-file -p HEAD:scripts/run-tests.sh",
        "scripts/run-tests.sh",
    ),
    ("git -C engine annotate src/lib.rs", "engine/src/lib.rs"),
    ("git -C engine log -L 1,1:src/lib.rs", "engine/src/lib.rs"),
    (
        "git -C engine grep -n needle -- src/lib.rs",
        "engine/src/lib.rs",
    ),
    ("git -C engine grep -n needle", "engine"),
    (
        "git -C engine -C .. blame scripts/run-tests.sh",
        "scripts/run-tests.sh",
    ),
    ("git -C engine log -p -- src/lib.rs", "engine/src/lib.rs"),
];

#[test]
fn git_reads_name_the_worktree_path_to_the_gate() {
    let unrelated = asked_about("other/thing.rs");
    for (command, path) in GIT_READS {
        let stand = stand();
        let answer = shell(&stand, &unrelated, &stand.checkout, command);
        let why = reason(&answer);
        assert!(
            why.contains(&format!("brief_me_on(target=\"{path}\")")),
            "{command}: {why}"
        );
    }
}

#[test]
fn an_explicit_worktree_supplies_relative_paths_from_outside() {
    let stand = stand();
    let cwd = stand.sandbox.path();
    let command = "git --git-dir proj/.git --work-tree proj grep needle -- engine/src/lib.rs";
    let why = reason(&shell(&stand, ASKED_ABOUT_SCRIPTS, cwd, command));
    assert!(
        why.contains("brief_me_on(target=\"engine/src/lib.rs\")"),
        "{why}"
    );
}

#[test]
fn git_reads_respect_the_asked_territory_and_repository_boundary() {
    let stand = stand();
    let outside = stand.sandbox.path().join("elsewhere");
    fs::create_dir(outside.join(".git")).unwrap();
    for command in [
        "git -C engine show HEAD:scripts/run-tests.sh",
        "git -C engine status",
        "git show HEAD",
        "git -C ../elsewhere show HEAD:notes.txt",
        "git --git-dir ../elsewhere/.git show HEAD:notes.txt",
    ] {
        let answer = shell(&stand, ASKED_ABOUT_SCRIPTS, &stand.checkout, command);
        assert!(answer.is_empty(), "{command}: {answer}");
    }
}
