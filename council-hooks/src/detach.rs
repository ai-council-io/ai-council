//! Start work that outlives the hook. What saves it is the hook EXITING right after: Claude Code
//! takes a live hook down with its whole tree — its group and every descendant on Linux and
//! macOS, the parent chain on Windows — and leaves an exited hook's children alone (HK-0.3).
//! A session of its own (Unix) or a process group and no console (Windows) only wins the race
//! where the hook exits between Claude Code's two waves of signals.
//!
//! What it does not do: wait for the child, report how it ended, or keep its output — a caller
//! that needs any of that is not fire-and-forget.

use std::io;
use std::path::Path;
use std::process::{Command, Stdio};

/// Start `program` with `args`, its streams on the null device, and return its process id.
pub fn spawn(program: &Path, args: &[&str]) -> io::Result<u32> {
    spawn_with_env(program, args, &[])
}

/// `spawn`, with `env` set for the child on top of this process's environment: a value that must
/// not be read off every process's arguments (a key) travels this way.
pub fn spawn_with_env(program: &Path, args: &[&str], env: &[(&str, &str)]) -> io::Result<u32> {
    let mut command = Command::new(program);
    command
        .args(args)
        .envs(env.iter().copied())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    detached(&mut command);
    Ok(command.spawn()?.id())
}

#[cfg(unix)]
fn detached(command: &mut Command) {
    use std::os::unix::process::CommandExt;
    // SAFETY: setsid is async-signal-safe, the only kind of call allowed between fork and exec.
    // It fails only for a process-group leader, which a freshly forked child is not.
    unsafe {
        command.pre_exec(|| {
            libc::setsid();
            Ok(())
        });
    }
}

#[cfg(windows)]
fn detached(command: &mut Command) {
    use std::os::windows::process::CommandExt;
    const DETACHED_PROCESS: u32 = 0x0000_0008;
    const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
    command.creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;
    use std::time::{Duration, Instant};

    #[test]
    fn the_child_leads_a_session_of_its_own() {
        let tmp = tempfile::tempdir().unwrap();
        let out = tmp.path().join("ids");
        let script = format!(
            "read -r _ _ _ _ _ sid _ < /proc/$$/stat; echo \"$$ $sid\" > {}",
            out.display()
        );
        spawn(Path::new("/bin/sh"), &["-c", &script]).unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while !out.exists() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(20));
        }
        let text = std::fs::read_to_string(&out).unwrap();
        let ids: Vec<&str> = text.split_whitespace().collect();
        assert_eq!(ids.len(), 2, "pid and session id, got {text:?}");
        assert_eq!(ids[0], ids[1], "the child is the leader of its own session");
        assert_ne!(ids[1], std::process::id().to_string());
    }
}
