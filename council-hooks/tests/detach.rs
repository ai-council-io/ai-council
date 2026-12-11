//! A detached child outlives the process that started it, on every platform the program ships
//! for. Parent and child are this test binary run again in two roles: the parent starts the
//! child through `detach::spawn` and ends at once, the shape of a fire-and-forget hook; the child
//! says it started, waits, and says it is still alive. On Unix the parent's process group is
//! then killed, as Claude Code takes a hook down (HK-0.3); a child left in that group dies there.
//!
//! What it does not see: Claude Code itself, and a hook killed while still alive — HK-0.3
//! measured that nothing saves a live hook's children, so the hook must exit.
//!
//! Self-contained on purpose: the cross-built test binary is run alone on macOS and Windows as
//! the HK-2 positive control, with no checkout and no shell beside it. The child is this binary
//! rather than a shell because a detached Windows process has no console, which is a property
//! of the shell under test, not of `detach`.

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

/// The directory both roles write into; set by the outer test, inherited by the child.
const PROBE_DIR: &str = "COUNCIL_HOOKS_DETACH_PROBE";
/// Long enough for the parent to be gone, and its group killed, before the child writes.
const CHILD_DELAY: Duration = Duration::from_secs(3);
/// How long the parent gives a child to start; a first run under a virus scanner is slow.
const START_LIMIT: Duration = Duration::from_secs(15);

fn role_args(role: &str) -> [&str; 5] {
    ["--exact", role, "--test-threads", "1", "--quiet"]
}

#[test]
fn parent_role() {
    if std::env::var_os(PROBE_DIR).is_none() {
        return;
    }
    let me = std::env::current_exe().expect("the test binary's path");
    council_hooks::detach::spawn(&me, &role_args("child_role")).expect("spawn the detached child");
    // Waits only so that "never started" and "killed with its parent" read apart; it then ends
    // with the child still running, which is the hook's exit the probe is about.
    wait_for(&PathBuf::from(dir_of_probe()).join("started"), START_LIMIT);
}

fn dir_of_probe() -> std::ffi::OsString {
    std::env::var_os(PROBE_DIR).expect("the probe directory")
}

#[test]
fn child_role() {
    let Some(dir) = std::env::var_os(PROBE_DIR) else {
        return;
    };
    let dir = PathBuf::from(dir);
    std::fs::write(dir.join("started"), b"started").expect("write the started mark");
    std::thread::sleep(CHILD_DELAY);
    std::fs::write(dir.join("alive"), b"alive").expect("write the alive mark");
}

#[test]
fn a_detached_child_outlives_the_process_that_started_it() {
    if std::env::var_os(PROBE_DIR).is_some() {
        return;
    }
    let tmp = tempfile::tempdir().unwrap();
    let mut parent = Command::new(std::env::current_exe().unwrap());
    parent.args(role_args("parent_role"));
    parent.env(PROBE_DIR, tmp.path()).stdout(Stdio::null());
    let parent_group = run_in_a_group_of_its_own(&mut parent);
    assert!(
        tmp.path().join("started").exists(),
        "the detached child never started: spawn succeeded and nothing ran in {START_LIMIT:?}"
    );
    assert!(
        !tmp.path().join("alive").exists(),
        "the child finished before its parent was gone: the probe proves nothing"
    );
    kill_group(parent_group);
    assert!(
        wait_for(
            &tmp.path().join("alive"),
            CHILD_DELAY + Duration::from_secs(20)
        ),
        "the detached child started and died with the process that started it"
    );
}

fn wait_for(path: &Path, limit: Duration) -> bool {
    let deadline = Instant::now() + limit;
    while !path.exists() && Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(50));
    }
    path.exists()
}

/// Run the parent to its end; returns its process group where the platform has one to kill.
#[cfg(unix)]
fn run_in_a_group_of_its_own(parent: &mut Command) -> Option<i32> {
    use std::os::unix::process::CommandExt;
    let mut child = parent.process_group(0).spawn().unwrap();
    let group = i32::try_from(child.id()).unwrap();
    assert!(child.wait().unwrap().success(), "the parent role failed");
    Some(group)
}

#[cfg(windows)]
fn run_in_a_group_of_its_own(parent: &mut Command) -> Option<i32> {
    assert!(parent.status().unwrap().success(), "the parent role failed");
    None
}

#[cfg(unix)]
fn kill_group(group: Option<i32>) {
    if let Some(group) = group {
        // SAFETY: kill with a negative pid signals a process group; nothing is dereferenced.
        // ESRCH (an empty group) is the expected answer when the child left it.
        unsafe {
            libc::kill(-group, libc::SIGKILL);
        }
    }
}

#[cfg(windows)]
fn kill_group(_group: Option<i32>) {}
