//! The process table, as far as a hook needs it: a process's parent, its name, which incarnation of
//! a pid it is, and whether a pid is alive. On Linux it reads `/proc`; on another Unix it asks `ps`,
//! as the bash hooks did on BSD userland.
//!
//! The start signature — written by `session-marker` beside a client's session id and compared by the
//! MCP bridge (`bridge::session`) — is `boot:<field 22 of /proc/<pid>/stat>` (clock ticks since boot, read
//! after the LAST `)` because a name may hold spaces and parentheses), else `wall:<LC_ALL=C ps -o
//! lstart=>` with runs of spaces made one. The two sources are not comparable — the wall clock is
//! re-derived from a clock NTP adjusts — so a reader compares only signatures of one prefix.
//!
//! What it does not do: Windows. There every answer is `None`, and a hook that needs one says so in
//! its log (HK-4.1).

use std::process::Command;

/// How an agent's client process is recognised (a property of the agent's dialect).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ClientProcess {
    /// A process whose name, or whose executable file's name, contains one of these is the client:
    /// Copilot CLI's process is named `MainThread` in the process table and `copilot` on disk;
    /// Antigravity runs as `agy` (its installer's copy) or as `antigravity` (its archive's file).
    pub names: &'static [&'static str],
    /// The variable in which the client declares its own pid to the hooks it starts, if it does.
    pub pid_var: Option<&'static str>,
    /// The variable in which the client hands its current session id to the hooks it starts, if it does.
    pub session_var: Option<&'static str>,
    /// Whether the client is a script an interpreter runs (Qwen Code and CodeBuddy under Node): such a
    /// client is also known by the path of its script (`script_of`). Off for a native client, so a
    /// wrapper script named for it — Codex's npm loader — is not taken for the process the bridge is a
    /// child of.
    pub script: bool,
    /// Whether the client starts its hooks from a helper process of its own program, a child of the
    /// process that starts its MCP servers — Amp runs its plugins in `amp run …/plugin-runtime.ts`. The
    /// session is then published under the farthest of the processes of that program in a row (`kin`),
    /// the one the bridge is a child of. Off for every other agent: two sessions started by one host of
    /// the same program would publish under that host, and each would read the other's.
    pub helper_runs_hooks: bool,
}

impl ClientProcess {
    /// Whether `pid`, named `name` in the process table, is this client. The executable, then the
    /// script, is asked only when the name does not tell, so a client known by its name costs no more.
    pub fn runs_as(&self, pid: u32, name: &str) -> bool {
        let named = |text: &str| self.names.iter().any(|known| text.contains(known));
        named(name)
            || program_of(pid).is_some_and(|program| named(&program))
            || (self.script && script_of(pid).is_some_and(|script| named(&script)))
    }
}

/// Another agent that runs a registration written for this one, known by its process's name.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Importer {
    pub agent: &'static str,
    /// The last part of the process's name contains this, case aside.
    pub name_contains: &'static str,
}

/// This process's ancestors, nearest first, each with the last part of its name (the whole path is
/// what `ps` gives on macOS). Stops at pid 1 or where the table has no answer.
pub fn ancestors() -> impl Iterator<Item = (u32, String)> {
    std::iter::successors(own_parent().filter(|p| *p > 1), |pid| {
        parent_of(*pid).filter(|p| *p > 1)
    })
    .map(|pid| {
        let name = name_of(pid).unwrap_or_default();
        let last = name.rsplit('/').next().unwrap_or_default().to_owned();
        (pid, last)
    })
}

pub fn own_parent() -> Option<u32> {
    #[cfg(unix)]
    {
        // SAFETY: getppid has no preconditions and cannot fail.
        let pid = unsafe { libc::getppid() };
        u32::try_from(pid).ok()
    }
    #[cfg(not(unix))]
    {
        None
    }
}

pub fn parent_of(pid: u32) -> Option<u32> {
    if let Some(fields) = stat_fields(pid) {
        return fields.get(1).and_then(|ppid| ppid.parse().ok());
    }
    ps(pid, "ppid=").and_then(|text| text.trim().parse().ok())
}

pub fn name_of(pid: u32) -> Option<String> {
    if let Some(text) = read_stat(pid) {
        let open = text.find('(')?;
        let close = text.rfind(')')?;
        return Some(text[open + 1..close].to_owned());
    }
    ps(pid, "comm=").map(|text| text.trim().to_owned())
}

/// The name of the file `pid` runs: the last part of `/proc/<pid>/exe` (a binary replaced while it
/// runs reads `<name> (deleted)`), else what `ps` calls the command, which on macOS is its path.
pub fn program_of(pid: u32) -> Option<String> {
    let path = std::fs::read_link(format!("/proc/{pid}/exe"))
        .ok()
        .map(|path| path.to_string_lossy().into_owned())
        .or_else(|| ps(pid, "comm=").map(|text| text.trim().to_owned()))?;
    let name = path.rsplit('/').next().unwrap_or_default();
    Some(name.trim_end_matches(" (deleted)").to_owned())
}

/// The script `pid`'s interpreter runs: the first argument after the program that is not an option —
/// `/proc/<pid>/cmdline` on Linux, else the words of `ps -o args=` (where a path holding a space is cut)
/// — and only when it is a file: `sh -c '<command>'` runs no script, and the command it was handed
/// (`council-hooks --agent codebuddy …`) names the agent without being it. A relative path is read
/// against the process's own folder, known on Linux only.
pub fn script_of(pid: u32) -> Option<String> {
    let args: Vec<String> = match std::fs::read(format!("/proc/{pid}/cmdline")) {
        Ok(raw) => raw
            .split(|byte| *byte == 0)
            .map(|arg| String::from_utf8_lossy(arg).into_owned())
            .collect(),
        Err(_) => ps(pid, "args=")?
            .split_whitespace()
            .map(str::to_owned)
            .collect(),
    };
    let script = args
        .into_iter()
        .skip(1)
        .find(|arg| !arg.is_empty() && !arg.starts_with('-'))?;
    let path = std::path::Path::new(&script);
    let file = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::fs::read_link(format!("/proc/{pid}/cwd"))
            .ok()?
            .join(path)
    };
    file.is_file().then_some(script)
}

/// How many processes `kin` names at most, `pid` included.
const KIN: usize = 4;

/// `pid`, then the ancestors next to it that run the same program file (`program_of`), nearest first:
/// an agent's own helper processes run its program — oh-my-pi starts its MCP servers from a worker
/// daemon (`omp`), OpenClaw from its supervisor's anchor (`node`), each a child of the agent's process
/// (measured 2026-12-07, HK-7.43). A process of another program — the shell an agent runs a command
/// through — ends the line, so a client beyond it, an outer one, is never named. Only `pid` where its
/// program is unknown.
pub fn kin(pid: u32) -> Vec<u32> {
    let mut line = vec![pid];
    let Some(program) = program_of(pid) else {
        return line;
    };
    let mut current = pid;
    while line.len() < KIN {
        let Some(parent) = parent_of(current).filter(|p| *p > 1) else {
            break;
        };
        if program_of(parent).as_deref() != Some(program.as_str()) {
            break;
        }
        line.push(parent);
        current = parent;
    }
    line
}

pub fn start_signature(pid: u32) -> Option<String> {
    let ticks = stat_fields(pid).and_then(|fields| fields.get(19).cloned());
    if let Some(ticks) = ticks.filter(|t| !t.is_empty() && t.bytes().all(|b| b.is_ascii_digit())) {
        return Some(format!("boot:{ticks}"));
    }
    let wall = ps(pid, "lstart=")?;
    let wall = wall.split_whitespace().collect::<Vec<_>>().join(" ");
    (!wall.is_empty()).then(|| format!("wall:{wall}"))
}

/// `kill -0`: some process has this number and this user may signal it.
pub fn alive(pid: u32) -> bool {
    #[cfg(unix)]
    {
        let Ok(pid) = libc::pid_t::try_from(pid) else {
            return false;
        };
        // SAFETY: signal 0 only checks that the pid exists and may be signalled.
        pid > 0 && unsafe { libc::kill(pid, 0) } == 0
    }
    #[cfg(not(unix))]
    {
        let _ = pid;
        false
    }
}

fn read_stat(pid: u32) -> Option<String> {
    std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()
}

/// The fields after the name: index 0 is the state (field 3), index 19 the start time (field 22).
fn stat_fields(pid: u32) -> Option<Vec<String>> {
    let text = read_stat(pid)?;
    let (_, after) = text.rsplit_once(')')?;
    Some(after.split_whitespace().map(str::to_owned).collect())
}

fn ps(pid: u32, column: &str) -> Option<String> {
    if cfg!(not(unix)) {
        return None;
    }
    let out = Command::new("ps")
        .args(["-o", column, "-p", &pid.to_string()])
        .env("LC_ALL", "C")
        .output()
        .ok()?;
    let text = String::from_utf8_lossy(&out.stdout).into_owned();
    (out.status.success() && !text.trim().is_empty()).then_some(text)
}
