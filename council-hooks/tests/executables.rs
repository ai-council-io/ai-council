//! Every executable a test writes for another process to run goes through
//! `support::write_executable` or `support::copy_program`. Written in place by the test process, it
//! can be held open for writing by a sibling test thread's fork, and the run is refused with ETXTBSY
//! — one test in twenty failed so under parallel threads, as a bridge "that did not start".
//!
//! Derived from the test sources, not from a list: a new test that copies the program or makes a
//! stand-in executable by hand fails here by file and line.

mod support;

use std::fs;
use std::path::Path;

/// What writing an executable by hand looks like in a test.
fn by_hand(line: &str) -> bool {
    let copies_the_program = line.contains("fs::copy(env!(\"CARGO_BIN_EXE_");
    let makes_executable =
        line.contains("0o755") && (line.contains("set_permissions") || line.contains("set_mode"));
    copies_the_program || makes_executable
}

#[test]
fn no_test_writes_an_executable_itself() {
    let tests = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests");
    let mut found = Vec::new();
    for entry in fs::read_dir(&tests).unwrap() {
        let path = entry.unwrap().path();
        let own = path
            .file_name()
            .is_some_and(|name| name == "executables.rs");
        if own || path.extension().is_none_or(|ext| ext != "rs") {
            continue;
        }
        let text = fs::read_to_string(&path).unwrap();
        for (number, line) in text.lines().enumerate() {
            if by_hand(line) {
                found.push(format!(
                    "{}:{}: {}",
                    path.display(),
                    number + 1,
                    line.trim()
                ));
            }
        }
    }
    assert!(
        found.is_empty(),
        "write these through support::write_executable / support::copy_program:\n{}",
        found.join("\n")
    );
}

#[cfg(unix)]
#[test]
fn a_written_executable_runs_and_says_what_it_was_given() {
    let dir = tempfile::tempdir().unwrap();
    let stand_in = dir.path().join("stand-in");
    support::write_executable(&stand_in, "#!/bin/sh\necho \"ran $1\"\n");
    let program = dir.path().join("council-hooks");
    support::copy_program(&program);

    let said = std::process::Command::new(&stand_in)
        .arg("x")
        .output()
        .unwrap();
    let copied = std::process::Command::new(&program)
        .arg("describe")
        .output()
        .unwrap();

    assert_eq!(support::stdout(&said), "ran x\n");
    assert!(copied.status.success(), "{copied:?}");
    assert_eq!(
        fs::read(&program).unwrap(),
        fs::read(env!("CARGO_BIN_EXE_council-hooks")).unwrap()
    );
}
