//! `call_file::of_call` on the shapes the bash hook's reader was written for. Parity with that
//! reader on the recorded corpus is held by the instrument run for HK-3.2 step A.1; these pin the
//! cases its comments name, each with a known answer.

use std::fs;
use std::path::Path;

use council_hooks::call_file::of_call;
use council_hooks::env::Env;
use serde_json::json;

fn project() -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    fs::create_dir_all(dir.path().join("src/sub")).unwrap();
    fs::write(dir.path().join("src/a.py"), "x").unwrap();
    fs::write(dir.path().join("src/sub/b.py"), "x").unwrap();
    fs::write(dir.path().join(".env"), "x").unwrap();
    fs::write(dir.path().join("my file.md"), "x").unwrap();
    dir
}

fn env(root: &Path) -> Env {
    Env::from_pairs([
        ("CLAUDE_PROJECT_DIR", root.to_str().unwrap()),
        ("HOME", "/nowhere"),
    ])
}

fn shell(root: &Path, command: &str) -> String {
    let payload = json!({"tool_name": "Bash", "cwd": root, "tool_input": {"command": command}});
    of_call(&payload.to_string(), &env(root), root)
}

fn real(path: &Path) -> String {
    path.canonicalize().unwrap().display().to_string()
}

#[test]
fn a_tool_that_names_its_file_is_taken_at_its_word() {
    let root = project();
    let payload = json!({"tool_name": "Read", "tool_input": {"file_path": "/any/where.rs"}});
    assert_eq!(
        of_call(&payload.to_string(), &env(root.path()), root.path()),
        "/any/where.rs"
    );
}

#[test]
fn the_first_real_project_file_a_command_names_is_the_call_s() {
    let root = project();
    assert_eq!(
        shell(root.path(), "sed -n 1,5p src/a.py"),
        real(&root.path().join("src/a.py"))
    );
    assert_eq!(
        shell(root.path(), "cat missing.py src/sub/b.py"),
        real(&root.path().join("src/sub/b.py"))
    );
}

#[test]
fn a_quoted_argument_is_one_word() {
    let root = project();
    // The jq filter mentions `.env`, a real file; the command reads package.json, which is absent.
    assert_eq!(shell(root.path(), "jq '.env | keys[]' package.json"), "");
    assert_eq!(
        shell(root.path(), "cat 'my file.md'"),
        real(&root.path().join("my file.md"))
    );
}

#[test]
fn a_cd_moves_where_relative_names_are_read_from() {
    let root = project();
    assert_eq!(
        shell(root.path(), "cd src && cat a.py"),
        real(&root.path().join("src/a.py"))
    );
    assert_eq!(
        shell(root.path(), "cd \"$D\" && cat a.py"),
        "",
        "a variable settles nothing"
    );
    assert_eq!(
        shell(root.path(), "echo cd /tmp; cat src/a.py"),
        real(&root.path().join("src/a.py"))
    );
}

#[test]
fn a_file_outside_the_project_is_no_call_s_file() {
    let root = project();
    let other = tempfile::tempdir().unwrap();
    fs::write(other.path().join("x.py"), "x").unwrap();
    let command = format!("cat {}", other.path().join("x.py").display());
    assert_eq!(shell(root.path(), &command), "");
}

#[test]
fn a_path_inside_a_quoted_program_is_found() {
    let root = project();
    let command = "python3 -c \"open('src/a.py').read()\"";
    assert_eq!(
        shell(root.path(), command),
        real(&root.path().join("src/a.py"))
    );
}

#[test]
fn a_file_edited_through_a_heredoc_is_seen() {
    let root = project();
    let command = "python3 - <<'PY'\nimport pathlib\np = pathlib.Path('src/a.py')\nPY";
    assert_eq!(
        shell(root.path(), command),
        real(&root.path().join("src/a.py"))
    );
}

#[test]
fn a_command_that_touches_no_file_says_nothing() {
    let root = project();
    for command in ["ls", "git status", "docker ps", "echo hello", "sleep 1"] {
        assert_eq!(shell(root.path(), command), "", "{command}");
    }
}

#[test]
fn a_name_shaped_like_a_file_that_is_not_there_is_skipped() {
    let root = project();
    let command = "grep -rn pattern --include=*.py nonexistent_xyz.py";
    assert_eq!(shell(root.path(), command), "");
    assert_eq!(
        shell(root.path(), "ls nowhere && cat -n src/a.py | head"),
        real(&root.path().join("src/a.py")),
        "control: the first REAL file wins over earlier noise"
    );
}

#[test]
fn an_unbalanced_quote_falls_back_rather_than_going_silent() {
    let root = project();
    assert_eq!(
        shell(root.path(), "cat my\\ file.md; echo it's here"),
        "",
        "a name the fallback cuts apart is not found"
    );
    assert_eq!(
        shell(root.path(), "cat src/a.py; echo it's here"),
        real(&root.path().join("src/a.py"))
    );
}

#[test]
fn shell_it_cannot_parse_answers_without_a_panic() {
    let root = project();
    for command in [
        "cat $(echo README.md)",
        "for f in README.md; do wc -l $f; done",
        "'",
        "\\",
    ] {
        let _ = shell(root.path(), command);
    }
}
