//! What the program reads from git, held to what the bash hooks read: the identity of an address
//! against `repo_identity.py identity` at the bash reference (`support::BASH_REFERENCE`), the
//! paths `git status` calls dirty against a real repository whose answer is known, and the changes
//! that count as work — a file the session created counts, a file git ignores, a vendored tree and
//! a screenshot do not.

mod support;

use std::io::Write;
use std::path::Path;
use std::process::{Command, Stdio};

use council_hooks::git;

const ADDRESSES: &[&str] = &[
    "https://github.com/Owner/Repo.git",
    "https://user:token@GitLab.example.com:8443/group/sub/repo.git/",
    "http://host/path/",
    "ssh://git@host.example:2222/team/repo",
    "git@github.com:Owner/Repo.git",
    "github.com:Owner/Repo",
    "file:///srv/git/repo.git",
    "/srv/git/repo.git/",
    "  https://example.com/a/b  ",
    "https://[2001:db8::1]:8080/a/b.git",
    "https://example.com",
    "relative/path",
    "",
    "C:/Users/x/repo",
];

fn hooks_python(file: &str, args: &[&str], stdin: &str) -> String {
    let script = support::reference_hook_dir().join(file);
    let mut child = Command::new("python3")
        .arg(script)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("python3 runs the hooks' own repo_identity.py");
    child
        .stdin
        .take()
        .unwrap()
        .write_all(stdin.as_bytes())
        .unwrap();
    String::from_utf8(child.wait_with_output().unwrap().stdout).unwrap()
}

#[test]
fn an_address_has_the_identity_the_hooks_give_it() {
    let answers = hooks_python(
        "repo_identity.py",
        &["identity"],
        &(ADDRESSES.join("\n") + "\n"),
    );
    let expected: Vec<&str> = answers.lines().collect();
    assert_eq!(
        expected.len(),
        ADDRESSES.len(),
        "one identity per address: {answers:?}"
    );
    for (address, wanted) in ADDRESSES.iter().zip(expected) {
        assert_eq!(git::identity(address), wanted, "address {address:?}");
    }
}

fn run(dir: &Path, args: &[&str]) {
    let done = Command::new("git")
        .arg("-C")
        .arg(dir)
        .args(args)
        .output()
        .unwrap();
    assert!(
        done.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&done.stderr)
    );
}

fn repository() -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    run(dir.path(), &["init", "-q", "-b", "main"]);
    run(dir.path(), &["config", "user.email", "t@t"]);
    run(dir.path(), &["config", "user.name", "t"]);
    std::fs::write(dir.path().join("kept.txt"), "kept\n").unwrap();
    std::fs::write(dir.path().join("moved.txt"), "moved\n").unwrap();
    run(dir.path(), &["add", "."]);
    run(dir.path(), &["commit", "-q", "-m", "first"]);
    dir
}

#[test]
fn a_remote_has_the_digest_the_hooks_send() {
    let dir = repository();
    run(
        dir.path(),
        &["remote", "add", "origin", "git@github.com:Owner/Repo.git"],
    );
    let wanted = hooks_python(
        "repo_identity.py",
        &["remote", dir.path().to_str().unwrap()],
        "",
    );
    assert_eq!(
        git::remote_digest(dir.path()),
        wanted.trim_end(),
        "the digest of origin"
    );
    let bare = repository();
    assert_eq!(git::remote_digest(bare.path()), "", "no origin, no digest");
}

#[test]
fn the_dirty_paths_are_every_name_git_status_gives() {
    let dir = repository();
    std::fs::write(dir.path().join("kept.txt"), "edited\n").unwrap();
    std::fs::write(dir.path().join("new file.txt"), "new\n").unwrap();
    run(dir.path(), &["mv", "moved.txt", "renamed.txt"]);
    let raw = git::run(
        dir.path(),
        &["status", "--porcelain=v1", "-z", "--untracked-files=all"],
    )
    .unwrap();
    let mut paths = git::status_paths(&raw);
    paths.sort();
    assert_eq!(
        paths,
        ["kept.txt", "moved.txt", "new file.txt", "renamed.txt"]
    );
}

#[test]
fn a_directory_that_is_no_repository_is_no_answer() {
    let dir = tempfile::tempdir().unwrap();
    assert_eq!(
        git::run(dir.path(), &["rev-parse", "--show-toplevel"]),
        None
    );
}

/// The changes that count as work in `dir`, sorted — `git::changed_files` under the packaged default.
fn work(dir: &Path) -> Vec<String> {
    let mut paths = git::changed_files(dir, council_hooks::config::DEFAULT_EXCLUDE);
    paths.sort();
    paths
}

#[test]
fn a_file_the_session_created_counts_as_work() {
    let dir = repository();
    std::fs::write(dir.path().join("notes.md"), "what I did\n").unwrap();
    assert_eq!(work(dir.path()), ["notes.md"]);
}

#[test]
fn junk_the_session_left_is_not_work() {
    let dir = repository();
    std::fs::write(dir.path().join(".gitignore"), "*.log\n").unwrap();
    run(dir.path(), &["add", ".gitignore"]);
    run(dir.path(), &["commit", "-qm", "ignore the logs"]);
    std::fs::write(dir.path().join("session.log"), "noise\n").unwrap();
    std::fs::create_dir(dir.path().join("node_modules")).unwrap();
    std::fs::write(dir.path().join("node_modules/x.js"), "1\n").unwrap();
    // A PNG's header carries NUL bytes; a file git would call binary is not a checklist's business.
    std::fs::write(
        dir.path().join("screenshot.png"),
        [
            0x89, b'P', b'N', b'G', 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d,
        ],
    )
    .unwrap();
    assert_eq!(work(dir.path()), Vec::<String>::new());
}

#[test]
fn a_tree_without_a_commit_counts_the_files_it_holds() {
    let dir = tempfile::tempdir().unwrap();
    run(dir.path(), &["init", "-q", "-b", "main"]);
    std::fs::write(dir.path().join("first.py"), "x = 1\n").unwrap();
    assert_eq!(work(dir.path()), ["first.py"]);
}

#[test]
fn a_refusal_is_an_answer_and_says_its_code() {
    let dir = tempfile::tempdir().unwrap();
    assert_eq!(
        git::ask(dir.path(), &["rev-parse", "--show-toplevel"]),
        git::Answer::Refused(128)
    );
    let repo = repository();
    let said = git::ask(repo.path(), &["rev-parse", "--is-inside-work-tree"]);
    assert_eq!(said, git::Answer::Said("true\n".to_owned()));
    assert_eq!(said.unasked(), None);
    assert_eq!(git::Answer::Refused(1).unasked(), None);
}
