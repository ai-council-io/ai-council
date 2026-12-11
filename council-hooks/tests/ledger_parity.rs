//! The window's ledgers and the render report against the REAL `common.sh` functions the context
//! hook commits them with: `hook_commit_convention_ledger`, `hook_commit_knowledge_ledger` and
//! `hook_file_render_report`.

mod support;

use std::path::Path;

use council_hooks::ledger;
use support::Sandbox;

fn now() -> i64 {
    let since = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap();
    i64::try_from(since.as_secs()).unwrap()
}

/// The files bash leaves in a window after committing `ledger` with `function`, and those the
/// program leaves at each second bash may have read its clock in.
fn committed(
    function: &str,
    ledger_text: &str,
    by_program: fn(&str, &Path, i64),
    files: &[&str],
) -> (Vec<String>, Vec<Vec<String>>) {
    let sandbox = Sandbox::new();
    let (bash_window, ledger_file) = (sandbox.path().join("bw"), sandbox.path().join("ledger"));
    std::fs::create_dir_all(&bash_window).unwrap();
    for file in files {
        std::fs::write(bash_window.join(file), "held 1\n").unwrap();
    }
    std::fs::write(&ledger_file, ledger_text).unwrap();
    let before = now();
    let script = format!("{function} \"$1\" \"$2\"");
    sandbox.bash(
        &script,
        &[
            &ledger_file.display().to_string(),
            &bash_window.display().to_string(),
        ],
    );
    let read = |dir: &Path| -> Vec<String> {
        files
            .iter()
            .map(|f| std::fs::read_to_string(dir.join(f)).unwrap_or_default())
            .collect()
    };
    let bash = read(&bash_window);
    let taken = ledger_text.is_empty() || !ledger_file.exists();
    assert!(taken, "control: bash took a non-empty ledger away");
    let program = by_program_at(sandbox.path(), before, ledger_text, by_program, files);
    (bash, program)
}

/// The program's windows at each second from `from` to just after now.
fn by_program_at(
    base: &Path,
    from: i64,
    ledger_text: &str,
    by_program: fn(&str, &Path, i64),
    files: &[&str],
) -> Vec<Vec<String>> {
    let read = |dir: &Path| -> Vec<String> {
        files
            .iter()
            .map(|f| std::fs::read_to_string(dir.join(f)).unwrap_or_default())
            .collect()
    };
    (from..=now() + 1)
        .map(|at| {
            let window = base.join(format!("pw{at}"));
            std::fs::create_dir_all(&window).unwrap();
            for file in files {
                std::fs::write(window.join(file), "held 1\n").unwrap();
            }
            by_program(ledger_text, &window, at);
            read(&window)
        })
        .collect()
}

#[test]
fn delivered_rules_are_committed_as_common_sh_commits_them() {
    let ledgers = ["k1 pending\nk2 pending\n\n  k3   pending\nk4", "", "only\n"];
    for text in ledgers {
        let (bash, program) = committed(
            "hook_commit_convention_ledger",
            text,
            ledger::commit_conventions,
            &["conventions-delivered"],
        );
        assert!(
            program.contains(&bash),
            "{text:?}: bash {bash:?} program {program:?}"
        );
    }
    let (bash, _) = committed(
        "hook_commit_convention_ledger",
        "a x\nb",
        ledger::commit_conventions,
        &["conventions-delivered"],
    );
    assert!(
        bash[0].starts_with("held 1\na ") && !bash[0].contains("\nb "),
        "control: {bash:?}"
    );
}

#[test]
fn shown_entries_are_committed_as_common_sh_commits_them() {
    let ledgers = ["f1 key1\nf2\n\nf3 \n  f4  k4 extra\nf5 k5", "", "f6\n"];
    let files = ["knowledge-shown", "knowledge-whole"];
    for text in ledgers {
        let (bash, program) = committed(
            "hook_commit_knowledge_ledger",
            text,
            ledger::commit_knowledge,
            &files,
        );
        assert!(
            program.contains(&bash),
            "{text:?}: bash {bash:?} program {program:?}"
        );
    }
    let (bash, _) = committed(
        "hook_commit_knowledge_ledger",
        "f key\ng",
        ledger::commit_knowledge,
        &files,
    );
    assert_eq!(
        bash[0], "held 1\nf\ng\n",
        "control: the last line without its end counts"
    );
}

/// What a report directory holds: (name, content).
fn listing(dir: &Path) -> Vec<(String, String)> {
    let mut found: Vec<(String, String)> = std::fs::read_dir(dir)
        .map(|entries| {
            entries
                .flatten()
                .map(|e| {
                    (
                        e.file_name().to_string_lossy().into_owned(),
                        std::fs::read_to_string(e.path()).unwrap_or_default(),
                    )
                })
                .collect()
        })
        .unwrap_or_default();
    found.sort();
    found
}

/// One report filed by bash and by the program, each into a session directory of its own.
fn file_both(sandbox: &Sandbox, i: usize, report: &str, name: &str) {
    let (bash_session, program_session) = (
        sandbox.path().join(format!("b{i}")),
        sandbox.path().join(format!("p{i}")),
    );
    std::fs::create_dir_all(&bash_session).unwrap();
    std::fs::create_dir_all(&program_session).unwrap();
    let file = bash_session.join("report");
    std::fs::write(&file, report).unwrap();
    let dest = bash_session.join("render-outbox").display().to_string();
    sandbox.bash(
        "hook_file_render_report \"$1\" \"$2\" \"$3\"",
        &[&file.display().to_string(), &dest, name],
    );
    ledger::file_render_report(report, &program_session.join("render-outbox"), name);
    let (bash, program) = (
        listing(&bash_session.join("render-outbox")),
        listing(&program_session.join("render-outbox")),
    );
    assert_eq!(program, bash, "{report:?} {name:?}");
    assert!(
        listing(&program_session)
            .iter()
            .all(|(n, _)| !n.starts_with(".report-")),
        "nothing left half-written"
    );
}

#[test]
fn a_render_report_is_filed_as_common_sh_files_it() {
    let sandbox = Sandbox::new();
    for (i, (report, name)) in [
        ("{\"a\":1}\n", "context-k"),
        ("", "context-k"),
        ("{}\n", ""),
    ]
    .iter()
    .enumerate()
    {
        file_both(&sandbox, i, report, name);
    }
    let filed = listing(&sandbox.path().join("b0/render-outbox"));
    assert_eq!(
        filed,
        [("context-k.json".to_owned(), "{\"a\":1}\n".to_owned())],
        "control"
    );
}
