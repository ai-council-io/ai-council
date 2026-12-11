//! `council-hooks place <what>` against the bash functions that named the same places — at the bash
//! reference (`support::BASH_REFERENCE`), under the same state root and hook log: the smoke legs and
//! the Python tests ask the program where its state is, and the program must answer what the hooks
//! always wrote to. The tree identity is also held to its known answer, not only to bash.

mod support;

use std::fs;
use std::path::Path;
use std::process::Command;

use support::{stdout, Sandbox};

fn place(sandbox: &Sandbox, args: &[&str]) -> String {
    let out = sandbox.program(&[&["place"], args].concat());
    assert!(
        out.status.success(),
        "place {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    stdout(&out)
}

fn by_bash(sandbox: &Sandbox, script: &str, args: &[&str]) -> String {
    let out = sandbox.bash(script, args);
    assert!(
        out.status.success(),
        "bash {script}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    let said = stdout(&out);
    format!("{}\n", said.trim_end_matches('\n'))
}

fn same(sandbox: &Sandbox, what: &[&str], script: &str) {
    assert_eq!(
        place(sandbox, what),
        by_bash(sandbox, script, &what[1..]),
        "{what:?}"
    );
}

#[test]
fn the_state_places_are_the_ones_bash_names() {
    let sandbox = Sandbox::new();
    same(&sandbox, &["state-root"], "_hook_state_root");
    same(&sandbox, &["project-state"], "hook_project_state_dir");
    same(&sandbox, &["session", "s-1"], "hook_session_dir \"$1\"");
    // An id that is not a session name lands in the shared bucket, never a lookalike.
    same(&sandbox, &["session", "../x"], "hook_session_dir \"$1\"");
    same(
        &sandbox,
        &["agent", "s-1", ""],
        "hook_agent_dir \"$1\" \"$2\"",
    );
    same(
        &sandbox,
        &["agent", "s-1", "a-7"],
        "hook_agent_dir \"$1\" \"$2\"",
    );
    same(
        &sandbox,
        &["agent", "s-1", "a/b"],
        "hook_agent_dir \"$1\" \"$2\"",
    );
    same(
        &sandbox,
        &["project-changed", "p-1"],
        "hook_project_changed_file \"$1\"",
    );
    same(&sandbox, &["side-log", "reanalyze"], "hook_side_log \"$1\"");
}

#[test]
fn a_project_resolution_is_kept_where_bash_kept_it() {
    let sandbox = Sandbox::new();
    let script = "hook_project_resolution_file \"$1\" \"$2\"";
    same(
        &sandbox,
        &["project-resolution", "/work/tree", "ai/council"],
        script,
    );
    // A key past 200 characters is kept by a digest of the directory instead.
    let long = format!("/work/{}", "d".repeat(230));
    same(&sandbox, &["project-resolution", &long, "council"], script);
}

#[test]
fn the_window_is_the_one_bash_opens_for_the_same_transcript() {
    let program = Sandbox::new();
    let bash = Sandbox::new();
    for sandbox in [&program, &bash] {
        let transcript = sandbox.path().join("t.jsonl");
        fs::write(&transcript, "{\"type\":\"user\"}\n").unwrap();
    }
    let window = |sandbox: &Sandbox, by_program: bool, agent: &str| {
        let transcript = sandbox.path().join("t.jsonl").display().to_string();
        let args = ["window", "s-1", agent, transcript.as_str()];
        let at = if by_program {
            place(sandbox, &args)
        } else {
            let script = "hook_window_dir \"$1\" \"$2\" \"$(hook_agent_transcript \"$3\" \"$2\")\"";
            by_bash(sandbox, script, &args[1..])
        };
        at.replacen(&sandbox.path().display().to_string(), "<sandbox>", 1)
    };
    assert_eq!(window(&program, true, ""), window(&bash, false, ""));
    // A compaction opens the next window, for both.
    for sandbox in [&program, &bash] {
        let mut text = fs::read_to_string(sandbox.path().join("t.jsonl")).unwrap();
        text.push_str("{\"type\":\"system\",\"subtype\":\"compact_boundary\"}\n");
        fs::write(sandbox.path().join("t.jsonl"), text).unwrap();
    }
    let after = window(&program, true, "");
    assert_eq!(after, window(&bash, false, ""));
    assert!(after.trim_end().ends_with("window-1"), "{after}");
    assert_eq!(window(&program, true, "a-7"), window(&bash, false, "a-7"));
}

#[test]
fn a_window_without_a_transcript_is_the_first() {
    let sandbox = Sandbox::new();
    same(
        &sandbox,
        &["window", "s-1", ""],
        "hook_window_dir \"$1\" \"$2\" \"\"",
    );
}

/// `git` in `at` with the variables a surrounding git run would leak removed.
fn git(at: &Path, args: &[&str]) {
    let done = Command::new("git")
        .arg("-C")
        .arg(at)
        .args(args)
        .env_remove("GIT_DIR")
        .env_remove("GIT_WORK_TREE")
        .status()
        .unwrap();
    assert!(done.success(), "git {args:?}");
}

/// A repository with one commit and a subdirectory.
fn git_repo(at: &Path) {
    fs::create_dir_all(at.join("sub")).unwrap();
    for args in [
        &["init", "-q"][..],
        &[
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "one",
        ],
    ] {
        git(at, args);
    }
}

/// A repository with no commit: its branch is unborn, so `rev-parse --abbrev-ref HEAD` refuses
/// while `rev-parse --show-toplevel` — the bridge's question — names the tree. Both roads must
/// name the same tree (`knowledge/note/6f3c0bd4cc85472d99999f6c908ee0d3`).
#[test]
fn a_tree_without_a_commit_is_named_as_the_bridge_names_it() {
    let sandbox = Sandbox::new();
    let repo = sandbox.path().join("fresh");
    fs::create_dir_all(repo.join("sub")).unwrap();
    git(&repo, &["init", "-q"]);
    let top = fs::canonicalize(&repo).unwrap().display().to_string();
    let known = council_hooks::reanalysis::digest_of(&top, 16);
    let dir = repo.join("sub").display().to_string();
    assert_eq!(place(&sandbox, &["tree-id", &dir]), format!("{known}\n"));
    let facts = council_hooks::git_facts::of_file(&repo.join("sub/a.md").display().to_string());
    assert_eq!(
        facts,
        Ok(council_hooks::git_facts::Facts {
            branch: String::new(),
            root: top,
            tree_id: known,
        }),
        "an unborn branch is no branch, and the tree is still the tree"
    );
}

#[test]
fn a_tree_is_named_as_the_hook_names_it_and_by_its_known_answer() {
    let sandbox = Sandbox::new();
    let repo = sandbox.path().join("my checkout");
    git_repo(&repo);
    let dir = repo.join("sub").display().to_string();
    let named = place(&sandbox, &["tree-id", &dir]);
    let by_bash = by_bash(
        &sandbox,
        "hook_tree_id \"$(hook_git -C \"$1\" rev-parse --show-toplevel)\"",
        &[&dir],
    );
    assert_eq!(named, by_bash);
    let top = fs::canonicalize(&repo).unwrap().display().to_string();
    let known = council_hooks::reanalysis::digest_of(&top, 16);
    assert_eq!(named, format!("{known}\n"));
    assert_eq!(named.trim_end().len(), 16);
    assert_eq!(place(&sandbox, &["tree-id-of-toplevel", &top]), named);
}

#[test]
fn outside_a_tree_there_is_no_identity() {
    let sandbox = Sandbox::new();
    let plain = sandbox.path().join("plain");
    fs::create_dir_all(&plain).unwrap();
    let out = sandbox.program(&["place", "tree-id", &plain.display().to_string()]);
    assert!(out.status.success());
    assert_eq!(stdout(&out), "\n");
    assert_eq!(place(&sandbox, &["tree-id-of-toplevel", ""]), "\n");
}

#[test]
fn an_unknown_place_or_a_missing_argument_is_refused() {
    let sandbox = Sandbox::new();
    for args in [
        vec!["place"],
        vec!["place", "nowhere"],
        vec!["place", "session"],
        vec!["place", "agent", "s-1"],
        vec!["place", "state-root", "extra"],
    ] {
        let out = sandbox.program(&args);
        assert_eq!(out.status.code(), Some(1), "{args:?}");
        assert!(stdout(&out).is_empty(), "{args:?}");
        let said = String::from_utf8_lossy(&out.stderr);
        assert!(
            said.contains("usage: council-hooks place"),
            "{args:?}: {said}"
        );
    }
}
