//! `placement::file_facts` against the real `repo_identity.py facts` on the same git trees — a
//! linked worktree, a clone, a clone without an address, an unrelated repository, no tree at all —
//! and `place` on its three answers: the session's repository, another of the project's, none.

mod support;

use std::fs;
use std::path::Path;
use std::process::Command;

use council_hooks::placement::{self, Facts};

fn git(at: &Path, args: &[&str]) {
    let done = Command::new("git")
        .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
        .arg(at)
        .args(args)
        .output()
        .unwrap();
    assert!(done.status.success(), "git {args:?} in {at:?}");
}

/// A repository with one commit and `origin` at `remote` (none when "").
fn repo(at: &Path, remote: &str) {
    fs::create_dir_all(at.join("src")).unwrap();
    git(at, &["init", "-q", "-b", "main"]);
    fs::write(at.join("src/a.py"), "a = 1\n").unwrap();
    git(at, &["add", "."]);
    git(at, &["commit", "-q", "-m", "first"]);
    if !remote.is_empty() {
        git(at, &["remote", "add", "origin", remote]);
    }
}

/// What `repo_identity.py facts` says, in `Facts`.
fn python_facts(file: &Path, session: &Path) -> Facts {
    let script = support::reference_hook_dir().join("repo_identity.py");
    let out = Command::new("python3")
        .arg("-I")
        .arg(script)
        .arg("facts")
        .arg(file)
        .arg(session)
        .output()
        .unwrap();
    let text = String::from_utf8(out.stdout).unwrap();
    let fields: Vec<&str> = text.trim_end_matches('\n').split('\u{1f}').collect();
    let field = |i: usize| fields.get(i).copied().unwrap_or("").to_owned();
    Facts {
        repo_path: field(0),
        same: field(1),
        remote: field(2),
        why: field(3),
    }
}

fn agree(file: &Path, session: &Path, same: &str) {
    let ours = placement::file_facts(file, session);
    assert_eq!(
        ours,
        python_facts(file, session),
        "{file:?} from {session:?}"
    );
    assert_eq!(ours.same, same, "{file:?}");
}

/// `git clone <from> <name>` beside it, under `dir`.
fn clone(dir: &Path, from: &Path, name: &str) -> std::path::PathBuf {
    git(dir, &["clone", "-q", from.to_str().unwrap(), name]);
    dir.join(name)
}

#[test]
fn the_facts_are_the_ones_repo_identity_py_gives() {
    let dir = tempfile::tempdir().unwrap();
    let session = dir.path().join("session");
    repo(&session, "https://example.com/team/app.git");
    let other_spelling = clone(dir.path(), &session, "clone");
    git(
        &other_spelling,
        &["remote", "set-url", "origin", "git@example.com:team/app"],
    );
    agree(&other_spelling.join("src/a.py"), &session, "remote");
    agree(&other_spelling.join("src/new/b.py"), &session, "remote");
    let no_address = clone(dir.path(), &session, "bare");
    git(&no_address, &["remote", "remove", "origin"]);
    agree(&no_address.join("src/a.py"), &session, "history");
    let linked = dir.path().join("linked");
    git(
        &session,
        &["worktree", "add", "-q", linked.to_str().unwrap()],
    );
    agree(&linked.join("src/a.py"), &session, "worktree");
    let other = dir.path().join("other");
    repo(&other, "https://example.com/team/other.git");
    agree(&other.join("src/a.py"), &session, "");
    agree(&dir.path().join("nowhere/notes.md"), &session, "");
}

#[test]
fn a_file_of_the_session_s_repository_is_placed_from_its_root() {
    let ours = Facts {
        repo_path: "src/a.py".into(),
        same: "remote".into(),
        ..Facts::default()
    };
    let prefixed = placement::place(&ours, Some("app"), || None);
    assert_eq!(prefixed, Ok("app/src/a.py".into()));
    assert_eq!(
        placement::place(&ours, None, || None),
        Ok("src/a.py".into())
    );
}

#[test]
fn another_repository_is_placed_only_when_it_is_one_of_the_project_s() {
    let sibling = Facts {
        repo_path: "x.py".into(),
        remote: "example.com/team/lib".into(),
        ..Facts::default()
    };
    let repos = || Some(vec![("example.com/team/lib".to_owned(), "lib".to_owned())]);
    assert_eq!(
        placement::place(&sibling, None, repos),
        Ok("lib/x.py".into())
    );
    let foreign = placement::place(&sibling, None, || Some(Vec::new()));
    let not_ours = "it is in another repository, not one of this project's";
    assert_eq!(foreign, Err(not_ours.into()));
    let unknown = placement::place(&sibling, None, || None);
    assert_eq!(
        unknown,
        Err("the project's repositories could not be read".into())
    );
}

#[test]
fn a_project_s_repositories_are_read_as_identity_and_name() {
    let body = r#"{"repositories": [
        {"name": "app", "canonical_url": "https://gl.example.com:443/Team/App.git"},
        {"name": "", "canonical_url": "https://example.com/x"},
        {"name": "nourl"}]}"#;
    let rows = placement::repositories(body).unwrap();
    assert_eq!(
        rows,
        vec![("gl.example.com/team/app".to_owned(), "app".to_owned())]
    );
    assert_eq!(placement::repositories(r#"{"detail": "Not found"}"#), None);
}
