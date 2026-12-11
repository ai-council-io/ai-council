//! What the hooks keep on this machine about a session's context delivery (ADR-149, HK-D2), and
//! what they say when a read of Council fails — `hook_delivery_charge` (with `delivery_count.py`),
//! `hook_announce_delivery_budget_spent`, `hook_handle_read_failure` and
//! `hook_emit_unavailable_notice` of `common.sh`, in their words and files.
//!
//! The count is shared with the bash hooks still beside the program, so on Unix it is changed under
//! the same `flock` the interpreter takes; on Windows, where no bash hook runs, under a lock
//! directory beside it.
//!
//! What it does not do: invalidate the project cache on a 404 (the caller holds which file it read);
//! send the failure metric the bash hook posted; read a count the way Python's `int()` reads digit
//! groups (`1_000` is 0 here) — the counter is only ever written as plain digits.

use std::fs;
use std::io::{Read, Seek, Write};
use std::path::Path;

/// `hook_delivery_charge`: add what was handed over to the session's count — only when the person has
/// a limit set (`counts`), and only a positive amount.
pub fn charge(session_dir: &Path, amount: u64, counts: bool) {
    if !counts || amount == 0 {
        return;
    }
    let counter = session_dir.join("delivered-chars");
    let Ok(mut file) = open_counter(&counter) else {
        return;
    };
    let _held = Held::take(&file, &counter);
    let mut text = String::new();
    let _ = file.read_to_string(&mut text);
    // `max(0, int(text.strip() or 0))`, and 0 for anything int() refuses.
    let current: u64 = text
        .trim()
        .parse::<i64>()
        .map_or(0, |n| u64::try_from(n).unwrap_or(0));
    if file.rewind().is_ok() && file.set_len(0).is_ok() {
        let _ = write!(file, "{}", current + amount);
    }
}

fn open_counter(counter: &Path) -> std::io::Result<fs::File> {
    let mut options = fs::OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    options.open(counter)
}

/// The counter's lock for as long as this lives.
struct Held(#[allow(dead_code)] Option<std::path::PathBuf>);

impl Held {
    #[cfg(unix)]
    fn take(file: &fs::File, _counter: &Path) -> Self {
        use std::os::unix::io::AsRawFd;
        // SAFETY: `flock` on a descriptor this process holds open; released when the file closes.
        unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX) };
        Self(None)
    }

    #[cfg(not(unix))]
    fn take(_file: &fs::File, counter: &Path) -> Self {
        let lock = counter.with_extension("lock");
        for _ in 0..200 {
            if fs::create_dir(&lock).is_ok() {
                return Self(Some(lock));
            }
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        Self(None)
    }
}

impl Drop for Held {
    fn drop(&mut self) {
        if let Some(lock) = &self.0 {
            let _ = fs::remove_dir(lock);
        }
    }
}

/// `hook_announce_delivery_budget_spent`: said ONCE per session, the first time a channel finds the
/// session's total spent — without it "no rules arrived" would read as "no rules apply".
pub fn announce_spent(session_dir: &Path) -> Option<&'static str> {
    let marker = session_dir.join("context-delivery-spent-announced");
    if marker.is_file() {
        return None;
    }
    let _ = fs::File::create(&marker);
    Some(SPENT)
}

const SPENT: &str = "AI Council: this session has used the context-delivery total set in Profile → Context delivery. Hooks no longer send project rules or file context; ask for them with list_conventions(), check_conventions_before_editing(paths=[...]) or brief_me_on(...).";

/// How the bash hook's curl was set: the notice names them.
pub struct Calling<'a> {
    pub retries: u32,
    pub timeout: &'a str,
    pub log_file: &'a str,
    /// Why the machine remembers the service away, when it does (`crate::away`): then nothing was
    /// asked, and the notice says so instead of counting attempts.
    pub away: Option<String>,
}

/// `hook_handle_read_failure SCOPE` for an answer with `status` ("000" when none came): the text
/// the agent is shown, `None` for a 404 — a missing project is not an outage.
pub fn read_failure_notice(scope: &str, status: &str, calling: &Calling) -> Option<String> {
    match status {
        "404" => None,
        "401" | "403" => Some(format!(
            "\n⚠️ **AI Council — {scope}: not authorized (HTTP {status})**\n\n\
             The AI Council token is missing, expired, or has no access to this project —\n\
             this is NOT a service outage. Check AI_COUNCIL_API_TOKEN in ~/.claude/settings.json\n\
             (Profile → API Keys), and restart Claude Code if needed.\n"
        )),
        "000" if calling.away.is_some() => Some(away_notice(
            scope,
            calling.away.as_deref().unwrap_or(""),
            calling.log_file,
        )),
        _ => Some(unavailable_notice(
            scope,
            &format!("curl_http_{status}"),
            calling,
        )),
    }
}

/// The notice when AI Council was not asked because this machine remembers it away (HK-7.44).
pub fn away_notice(scope: &str, cause: &str, log: &str) -> String {
    let seconds = crate::away::REMEMBERED.as_secs();
    format!(
        "\n⚠️ **AI Council UNAVAILABLE — {scope}**\n\n\
         AI Council is not answering on this machine ({cause}). The hooks do not wait for it:\n\
         they ask again within {seconds} s, and the agent goes on without it meanwhile.\n\n\
         This means the project's conventions, knowledge entries and architecture rules\n\
         were NOT APPLIED to this action automatically.\n\n\
         What the agent should do:\n\
         1. Tell the user, in a clearly marked block at the start of the reply, that\n   \
         AI Council is unavailable right now.\n\
         2. If the task touches sensitive code, act as conservatively as possible.\n\
         3. The hook log `{log}` names the cause.\n"
    )
}

/// Why the machine remembers the service of `url` away, if it does.
pub fn remembered_away(config: &crate::config::Config, url: &str) -> Option<String> {
    crate::away::Away::of(&config.state_root, url).recalled()
}

/// `hook_emit_unavailable_notice SCOPE REASON`.
pub fn unavailable_notice(scope: &str, reason: &str, calling: &Calling) -> String {
    let (retries, timeout, log) = (calling.retries, calling.timeout, calling.log_file);
    format!(
        "\n⚠️ **AI Council UNAVAILABLE — {scope}**\n\n\
         Could not get context from AI Council after {retries} attempts\n\
         (reason: {reason}, per-attempt timeout {timeout}s).\n\n\
         This means the project's conventions, knowledge entries and architecture rules\n\
         were NOT APPLIED to this action automatically.\n\n\
         What the agent should do:\n\
         1. Tell the user, in a clearly marked block at the start of the reply, that\n   \
         AI Council is unavailable right now.\n\
         2. If the task touches sensitive code, try the MCP tools by hand:\n   \
         `brief_me_on`, `list_conventions`, `check_conventions_before_editing`.\n   \
         If they are unavailable too, act as conservatively as possible.\n\
         3. After the reply, check `docker compose ps api-gateway telemetry-service`\n   \
         and the hook log `{log}`.\n"
    )
}
