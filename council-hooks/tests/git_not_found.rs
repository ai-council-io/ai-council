//! A machine where git cannot be run at all: what the program says about a file must say THAT, not
//! that the file is in no git tree. The trees here are real repositories, made before git is taken
//! off the PATH, so "in no tree" is false for every file this file asks about.
//!
//! The whole test binary runs with a PATH that holds no git (set once, before any test asks), which
//! is why these tests live in a file of their own.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::OnceLock;

use council_hooks::git::{self, Answer};
use council_hooks::{git_facts, placement};

struct Stand {
    session: PathBuf,
    foreign: PathBuf,
    _dir: tempfile::TempDir,
}

fn repo(at: &Path) {
    fs::create_dir_all(at.join("services")).unwrap();
    fs::write(at.join("services/x.py"), "x = 1\n").unwrap();
    for args in [
        &["init", "-q", "-b", "main"][..],
        &["add", "."],
        &["commit", "-q", "-m", "first"],
    ] {
        let done = Command::new("git")
            .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
            .arg(at)
            .args(args)
            .output()
            .unwrap();
        assert!(done.status.success(), "git {args:?} in {at:?}");
    }
}

/// Two real repositories, then a PATH of one empty directory for the rest of the binary's life.
fn stand() -> &'static Stand {
    static STAND: OnceLock<Stand> = OnceLock::new();
    STAND.get_or_init(|| {
        let dir = tempfile::tempdir().unwrap();
        let session = dir.path().join("session");
        let foreign = dir.path().join("foreign");
        repo(&session);
        repo(&foreign);
        let empty = dir.path().join("no-git-here");
        fs::create_dir(&empty).unwrap();
        std::env::set_var("PATH", &empty);
        Stand {
            session,
            foreign,
            _dir: dir,
        }
    })
}

#[test]
fn git_that_is_not_there_is_not_a_refusal() {
    let stand = stand();
    assert_eq!(
        git::ask(&stand.session, &["rev-parse", "--show-prefix"]),
        Answer::NotRun
    );
    assert_eq!(
        git::run(&stand.session, &["rev-parse", "--show-prefix"]),
        None
    );
}

#[test]
fn a_file_of_another_repository_is_not_said_to_be_in_no_tree() {
    let stand = stand();
    let facts = placement::file_facts(&stand.foreign.join("services/x.py"), &stand.session);
    assert_eq!(
        facts,
        placement::Facts {
            why: git::NOT_RUN.to_owned(),
            ..placement::Facts::default()
        }
    );
    assert_eq!(git::NOT_RUN, "git could not be run here");
}

#[test]
fn a_file_below_the_session_is_not_placed_as_a_directory_that_is_no_tree() {
    let stand = stand();
    let facts = placement::file_facts(&stand.session.join("services/x.py"), &stand.session);
    assert_eq!(
        facts.same, "",
        "the session's directory is a tree nobody could ask"
    );
    assert_eq!(facts.repo_path, "");
    assert_eq!(facts.why, git::NOT_RUN);
}

#[test]
fn the_context_hook_s_reading_says_git_could_not_be_run() {
    let stand = stand();
    let file = stand.session.join("services/x.py");
    assert_eq!(
        git_facts::of_file(&file.display().to_string()),
        Err(git::NOT_RUN.to_owned())
    );
}
