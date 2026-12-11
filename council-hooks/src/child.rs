//! One question to a child process inside a time limit: its exit code and output, or why there is
//! none — it failed to start, or it ran out of time or was ended by a signal (`NoAnswer`). The caller
//! shapes the command (its stdin, and its stderr for `output_within`); this takes the output.
//!
//! On Unix the child leads a process group of its own, and running out of time kills the whole group,
//! so a grandchild still holding the pipe (a shell's `sleep`, a CLI's helper) cannot keep the read —
//! and the agent's call — waiting past the limit. On Windows only the child is killed: a grandchild
//! that holds the pipe there holds the read until it ends.

use std::io::{Read, Write};
use std::process::{Child, Command, Stdio};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

/// What a child that finished in time answered: its exit code and both streams, as bytes.
pub struct Captured {
    pub code: i32,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

/// Why a child gave no exit code to read.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum NoAnswer {
    /// It could not be started: the program is not there, may not be run, or is busy being written
    /// (ETXTBSY) — the operating system's own words.
    NotStarted(String),
    /// It started and did not finish: it ran past its limit (its group is killed) or a signal ended it.
    Unfinished,
}

/// `command`'s exit code and stdout (lossy UTF-8), or `None` — see the module.
pub fn output_within(command: &mut Command, limit: Duration) -> Option<(i32, String)> {
    answer_within(command, limit).ok()
}

/// `output_within`, saying why there is no answer when there is none.
pub fn answer_within(command: &mut Command, limit: Duration) -> Result<(i32, String), NoAnswer> {
    let (code, stdout, _) = run_within(command, limit, false, None)?;
    Ok((code, String::from_utf8_lossy(&stdout).into_owned()))
}

/// `command`'s exit code, stdout and stderr, both read whole, or `None` — see the module.
pub fn capture_within(command: &mut Command, limit: Duration) -> Option<Captured> {
    let (code, stdout, stderr) = run_within(command, limit, true, None).ok()?;
    Some(Captured {
        code,
        stdout,
        stderr,
    })
}

/// `capture_within`, with `input` written to the child's stdin and the pipe then closed — for a
/// service that answers what it is sent and ends when its input does; why there is no answer when
/// there is none.
pub fn capture_fed_within(
    command: &mut Command,
    input: &[u8],
    limit: Duration,
) -> Result<Captured, NoAnswer> {
    let (code, stdout, stderr) = run_within(command, limit, true, Some(input.to_vec()))?;
    Ok(Captured {
        code,
        stdout,
        stderr,
    })
}

fn run_within(
    command: &mut Command,
    limit: Duration,
    with_stderr: bool,
    input: Option<Vec<u8>>,
) -> Result<(i32, Vec<u8>, Vec<u8>), NoAnswer> {
    own_group(command);
    command.stdout(Stdio::piped());
    if with_stderr {
        command.stderr(Stdio::piped());
    }
    if input.is_some() {
        command.stdin(Stdio::piped());
    }
    let mut child = command
        .spawn()
        .map_err(|error| NoAnswer::NotStarted(error.to_string()))?;
    feed(child.stdin.take(), input);
    let stdout = drain(child.stdout.take());
    let stderr = drain(child.stderr.take());
    let code = finished_within(&mut child, limit);
    let out = stdout.join().unwrap_or_default();
    let err = stderr.join().unwrap_or_default();
    code.map(|code| (code, out, err))
        .ok_or(NoAnswer::Unfinished)
}

/// Write `input` and close the pipe on a thread of its own, so a child that answers before it has
/// read everything cannot stall the write; a child that has exited makes it a broken pipe, ignored.
fn feed(pipe: Option<impl Write + Send + 'static>, input: Option<Vec<u8>>) {
    if let (Some(mut pipe), Some(input)) = (pipe, input) {
        thread::spawn(move || {
            let _ = pipe.write_all(&input);
        });
    }
}

/// Read a pipe to its end on a thread of its own, so a child that fills one pipe while the other is
/// read cannot stall; no pipe reads as nothing.
fn drain(pipe: Option<impl Read + Send + 'static>) -> JoinHandle<Vec<u8>> {
    thread::spawn(move || {
        let mut out = Vec::new();
        if let Some(mut pipe) = pipe {
            let _ = pipe.read_to_end(&mut out);
        }
        out
    })
}

/// The child's exit code, or `None` when it ran past `limit` (its group is killed) or ended by a signal.
fn finished_within(child: &mut Child, limit: Duration) -> Option<i32> {
    let deadline = Instant::now() + limit;
    while Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(status)) => return status.code(),
            Ok(None) => thread::sleep(Duration::from_millis(5)),
            Err(_) => return None,
        }
    }
    kill_group(child);
    let _ = child.wait();
    None
}

#[cfg(unix)]
fn own_group(command: &mut Command) {
    use std::os::unix::process::CommandExt;
    command.process_group(0);
}

#[cfg(not(unix))]
fn own_group(_command: &mut Command) {}

#[cfg(unix)]
fn kill_group(child: &mut Child) {
    match libc::pid_t::try_from(child.id()) {
        // SAFETY: kill(2) with a negative pid signals the group the child leads (`own_group`).
        Ok(pid) if pid > 0 => unsafe {
            libc::kill(-pid, libc::SIGKILL);
        },
        _ => {
            let _ = child.kill();
        }
    }
}

#[cfg(not(unix))]
fn kill_group(child: &mut Child) {
    let _ = child.kill();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_program_that_is_not_there_did_not_start() {
        let mut command = Command::new("/nonexistent/council-hooks-no-such-program");
        let answer = answer_within(&mut command, Duration::from_secs(5));
        assert!(
            matches!(&answer, Err(NoAnswer::NotStarted(why)) if why.contains("os error 2")),
            "{answer:?}"
        );
    }

    #[cfg(unix)]
    #[test]
    fn a_child_past_its_limit_did_not_finish() {
        let mut command = Command::new("sleep");
        command.arg("5");
        let answer = answer_within(&mut command, Duration::from_millis(200));
        assert_eq!(answer, Err(NoAnswer::Unfinished));
    }

    #[cfg(unix)]
    #[test]
    fn a_refusal_is_an_answer() {
        let mut command = Command::new("sh");
        command.args(["-c", "echo said; exit 3"]);
        let answer = answer_within(&mut command, Duration::from_secs(5));
        assert_eq!(answer, Ok((3, "said\n".to_owned())));
    }
}
