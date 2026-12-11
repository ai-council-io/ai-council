//! A git that starts and never answers: the program waits its time limit, then says git did not
//! finish — neither "in no git tree" nor "git could not be run". The `git` here is a shell script
//! first on a PATH set once for this binary, which is why it is a file of its own: it refuses any
//! question that asks `--abbrev-ref` at once (exit 128) and sleeps on every other — so the context
//! hook's first question is refused and the one it asks after the refusal hangs.
#![cfg(unix)]

mod support;

use std::fs;
use std::path::PathBuf;
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use council_hooks::git::{self, Answer};
use council_hooks::{git_facts, placement};

struct Stand {
    session: PathBuf,
    file: PathBuf,
    _dir: tempfile::TempDir,
}

fn stand() -> &'static Stand {
    static STAND: OnceLock<Stand> = OnceLock::new();
    STAND.get_or_init(|| {
        let dir = tempfile::tempdir().unwrap();
        let bin = dir.path().join("bin");
        fs::create_dir(&bin).unwrap();
        let shim = bin.join("git");
        support::write_executable(
            &shim,
            "#!/bin/sh\ncase \"$*\" in *--abbrev-ref*) exit 128 ;; esac\nsleep 30\n",
        );
        let session = dir.path().join("session");
        fs::create_dir(&session).unwrap();
        let file = dir.path().join("elsewhere/notes.md");
        std::env::set_var("PATH", format!("{}:/bin:/usr/bin", bin.display()));
        Stand {
            session,
            file,
            _dir: dir,
        }
    })
}

#[test]
fn a_git_that_never_answers_is_told_from_one_that_is_missing() {
    let stand = stand();
    let started = Instant::now();
    let facts = placement::file_facts(&stand.file, &stand.session);
    assert_eq!(facts.why, git::UNFINISHED);
    assert_eq!(git::UNFINISHED, "git did not finish its answer here");
    assert_eq!((facts.same.as_str(), facts.repo_path.as_str()), ("", ""));
    assert!(
        started.elapsed() < git::TIMEOUT + Duration::from_secs(3),
        "one question, inside its limit: {:?}",
        started.elapsed()
    );
}

#[test]
fn the_answer_says_it_did_not_finish() {
    assert_eq!(
        git::ask(&stand().session, &["rev-parse", "--git-dir"]),
        Answer::Unfinished
    );
}

#[test]
fn the_reason_of_a_refusal_is_asked_inside_the_same_limit() {
    let stand = stand();
    let file = stand.session.join("notes.md");
    let started = Instant::now();
    let answer = git_facts::of_file(&file.display().to_string());
    assert_eq!(answer, Err(git::UNFINISHED.to_owned()));
    assert!(
        started.elapsed() < git::TIMEOUT + Duration::from_secs(3),
        "the second git is bounded too: {:?}",
        started.elapsed()
    );
}
