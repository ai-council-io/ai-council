//! Where the program keeps things on the machine, each under an `AI_COUNCIL_*` variable that moves
//! it (ADR-123). On Linux and macOS the state root and the session markers are where the bash hooks
//! kept them, so a machine updated from them keeps its state; `tests/unit/test_council_hooks` holds
//! them to those places.
//!
//! The log is the exception: it lies in the hooks root (`ai-council-hooks.log`), in the person's
//! own home, on every system — not in the machine's shared `/tmp`, where one user's file kept every
//! other user's lines out (owner's decision HK-D17). A hooks root moved by its variable takes the
//! log with it.
//!
//! On Windows the state root and the session markers are in `%TEMP%`, which is the person's own: it
//! lies in their profile and takes its permissions, so nothing more is set on it. The hooks root is
//! `%USERPROFILE%\.claude\hooks` (no `HOME` there), written with Windows' separators, as the paths
//! written into agents' settings are.

use std::path::PathBuf;

use crate::env::Env;

pub const STATE_ROOT: &str = "AI_COUNCIL_STATE_ROOT";
pub const HOOK_LOG_FILE: &str = "AI_COUNCIL_HOOK_LOG_FILE";
pub const HOOKS_ROOT: &str = "AI_COUNCIL_HOOKS_ROOT";
/// Where a client's current session id waits for Council's stdio MCP bridge (`council-hooks mcp-bridge`).
pub const SESSION_MARKER_DIR: &str = "AI_COUNCIL_SESSION_MARKER_DIR";

/// The log's name in the hooks root, when nothing names the log.
pub const LOG_NAME: &str = "ai-council-hooks.log";

/// Every place the program keeps something, as the variable that moves it.
pub const ALL: [&str; 4] = [STATE_ROOT, HOOK_LOG_FILE, HOOKS_ROOT, SESSION_MARKER_DIR];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Places {
    pub state_root: PathBuf,
    pub log_file: PathBuf,
    pub hooks_root: PathBuf,
}

impl Places {
    pub fn resolve(env: &Env) -> Self {
        Self {
            state_root: resolved(env, STATE_ROOT),
            log_file: resolved(env, HOOK_LOG_FILE),
            hooks_root: resolved(env, HOOKS_ROOT),
        }
    }
}

/// The value of `name` when it is set, else its default — `${NAME:-default}`.
pub fn resolved(env: &Env, name: &str) -> PathBuf {
    match env.get(name) {
        Some(value) => PathBuf::from(value),
        None => default_of(env, name),
    }
}

/// The default of one place in this environment. A name that is not a place has none.
pub fn default_of(env: &Env, name: &str) -> PathBuf {
    match name {
        STATE_ROOT => default_state_root(),
        HOOK_LOG_FILE => resolved(env, HOOKS_ROOT).join(LOG_NAME),
        HOOKS_ROOT => default_hooks_root(env),
        SESSION_MARKER_DIR => default_session_marker_dir(),
        _ => PathBuf::new(),
    }
}

#[cfg(unix)]
fn default_state_root() -> PathBuf {
    PathBuf::from(format!("/tmp/.ai-council-state-{}", user_id()))
}

#[cfg(unix)]
fn default_session_marker_dir() -> PathBuf {
    PathBuf::from(format!("/tmp/.ai-council-mcp-sessions-{}", user_id()))
}

#[cfg(windows)]
fn default_session_marker_dir() -> PathBuf {
    std::env::temp_dir().join(".ai-council-mcp-sessions")
}

#[cfg(windows)]
fn default_state_root() -> PathBuf {
    std::env::temp_dir().join(".ai-council-state")
}

/// `$HOME/.claude/hooks`, and with HOME unset what bash makes of it: `/.claude/hooks`.
fn default_hooks_root(env: &Env) -> PathBuf {
    let home = env.home().unwrap_or("");
    native(&format!("{home}/.claude/hooks"))
}

/// `path` with this system's separator: on Windows a `/` joined onto `C:\Users\x` becomes `\`.
pub fn native(path: &str) -> PathBuf {
    PathBuf::from(with_separator(path, std::path::MAIN_SEPARATOR))
}

fn with_separator(path: &str, separator: char) -> String {
    if separator == '/' {
        path.to_owned()
    } else {
        path.replace('/', &separator.to_string())
    }
}

#[cfg(unix)]
pub(crate) fn user_id() -> u32 {
    // SAFETY: getuid has no preconditions and cannot fail.
    unsafe { libc::getuid() }
}

#[cfg(test)]
mod tests {
    use super::with_separator;

    #[test]
    fn a_windows_home_gets_one_kind_of_separator() {
        assert_eq!(
            with_separator(r"C:\Users\anna/.claude/hooks", '\\'),
            r"C:\Users\anna\.claude\hooks"
        );
        assert_eq!(
            with_separator("/home/anna/.claude/hooks", '/'),
            "/home/anna/.claude/hooks"
        );
    }
}
