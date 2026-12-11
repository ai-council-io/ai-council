//! The session's delivery count and the read-failure notices against the REAL bash side:
//! `delivery_count.py` (what `hook_delivery_charge` runs), `hook_announce_delivery_budget_spent`
//! and `hook_handle_read_failure` of `common.sh`.

mod support;

use std::path::{Path, PathBuf};
use std::process::Command;

use council_hooks::delivery::{self, Calling};
use support::{stdout, Sandbox};

fn counter_script() -> PathBuf {
    support::reference_hook_dir().join("delivery_count.py")
}

fn python_charge(counter: &Path, amount: &str) {
    let done = Command::new("python3")
        .arg(counter_script())
        .arg(counter)
        .arg(amount)
        .status()
        .unwrap();
    assert!(done.success());
}

#[test]
fn a_charge_adds_as_delivery_count_py_adds() {
    let base = tempfile::tempdir().unwrap();
    for (i, held) in [
        None,
        Some(""),
        Some("12"),
        Some(" 7\n"),
        Some("-5"),
        Some("12a"),
        Some("0042"),
    ]
    .iter()
    .enumerate()
    {
        let (python_dir, program_dir) = (
            base.path().join(format!("y{i}")),
            base.path().join(format!("p{i}")),
        );
        for dir in [&python_dir, &program_dir] {
            std::fs::create_dir_all(dir).unwrap();
            if let Some(text) = held {
                std::fs::write(dir.join("delivered-chars"), text).unwrap();
            }
        }
        python_charge(&python_dir.join("delivered-chars"), "30");
        delivery::charge(&program_dir, 30, true);
        let read = |dir: &Path| std::fs::read_to_string(dir.join("delivered-chars")).unwrap();
        assert_eq!(read(&program_dir), read(&python_dir), "{held:?}");
    }
}

#[test]
fn without_a_limit_nothing_is_counted() {
    let base = tempfile::tempdir().unwrap();
    let quiet = base.path().join("quiet");
    std::fs::create_dir_all(&quiet).unwrap();
    delivery::charge(&quiet, 30, false);
    delivery::charge(&quiet, 0, true);
    assert!(
        !quiet.join("delivered-chars").exists(),
        "no limit, nothing to count"
    );
}

#[test]
fn the_program_and_the_interpreter_count_into_one_file_together() {
    let dir = tempfile::tempdir().unwrap();
    let counter = dir.path().join("delivered-chars");
    let pythons: Vec<_> = (0..12)
        .map(|_| {
            Command::new("python3")
                .arg(counter_script())
                .arg(&counter)
                .arg("1")
                .spawn()
                .unwrap()
        })
        .collect();
    let threads: Vec<_> = (0..12)
        .map(|_| {
            let session = dir.path().to_path_buf();
            std::thread::spawn(move || delivery::charge(&session, 1, true))
        })
        .collect();
    threads.into_iter().for_each(|t| t.join().unwrap());
    pythons
        .into_iter()
        .for_each(|mut p| assert!(p.wait().unwrap().success()));
    assert_eq!(
        std::fs::read_to_string(&counter).unwrap(),
        "24",
        "a charge was lost"
    );
}

#[test]
fn the_spent_total_is_announced_once_as_common_sh_announces_it() {
    let sandbox = Sandbox::new();
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let bash_dir = council_hooks::state::ensure_session_dir(&root, "s-bash").unwrap();
    let program_dir = council_hooks::state::ensure_session_dir(&root, "s-program").unwrap();
    let first = stdout(&sandbox.bash("hook_announce_delivery_budget_spent s-bash", &[]));
    assert_eq!(
        delivery::announce_spent(&program_dir).map(|t| format!("{t}\n")),
        Some(first)
    );
    let again = stdout(&sandbox.bash("hook_announce_delivery_budget_spent s-bash", &[]));
    assert_eq!(
        (delivery::announce_spent(&program_dir), again.as_str()),
        (None, ""),
        "once"
    );
    assert!(
        bash_dir.join("context-delivery-spent-announced").is_file(),
        "control"
    );
}

#[test]
fn a_failed_read_is_told_as_hook_handle_read_failure_tells_it() {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_RETRIES", "5");
    sandbox.set("AI_COUNCIL_TIMEOUT", "5");
    let log = sandbox.var("AI_COUNCIL_HOOK_LOG_FILE");
    let calling = Calling {
        retries: 5,
        timeout: "5",
        log_file: &log,
        away: None,
    };
    for status in ["401", "403", "404", "500", "000", "200-not-a-render"] {
        let script = "HOOK_HTTP_CODE=\"$2\" hook_handle_read_failure \"$1\"";
        let bash = stdout(&sandbox.bash(script, &["Read context for src/a.py", status]));
        let program = delivery::read_failure_notice("Read context for src/a.py", status, &calling);
        assert_eq!(program.unwrap_or_default(), bash, "HTTP {status}");
    }
    let outage = delivery::read_failure_notice("x", "000", &calling).unwrap();
    assert!(
        outage.contains("AI Council UNAVAILABLE") && outage.contains("curl_http_000"),
        "control"
    );
}
