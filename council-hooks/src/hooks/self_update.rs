//! `self-update` (at the start of a session, fire-and-forget): keep a download-mode install current,
//! as `self-update.sh` did (ADR-201, HK-7.6). The hook hands everything to a detached copy —
//! `council-hooks update-check`, a service subcommand, so the MCP bridge of an agent without hooks
//! starts the very same check (`mcp-bridge --self-update`, HK-D21) — and exits: no agent but Claude
//! Code runs a hook in the background, so a network wait here would hold the session's start. The copy compares
//! the digest Council advertises (`<download_base>/agent/ai-council-hooks.tar.gz.sha256`) with the
//! one the installer recorded (`<hooks root>/.ai-council-hooks-state.json`); when they differ the
//! new version's own build installs itself from the archive it came in (`self_update_install.rs`,
//! HK-D16 — no bash), so the install follows the agents on the machine.
//!
//! Every check leaves one line in `.self-update-status` (`last_run=… verdict=…`), written whole by
//! a rename, and then tells Council what this computer's install is (`report-machine`, HK-7.4).
//! Two starts close together are kept from running two installers by a lock (`.self-update.lock`,
//! held for the digest check only, taken over after 60 s from a run that died) and by the attempt
//! record (`.self-update-attempt`): the same version is tried again only once its last attempt is
//! 600 s old; a newer one at once. The key handed to the installer is the one Claude Code's settings
//! hold, else the key file the installer wrote — never this process's own token, which in a chat is
//! the dialog user's and short-lived.
//!
//! What it does not do: touch a link-mode install (a checkout updates through git), or run where the
//! program cannot run. Under opencode, which has no session start, it runs when opencode loads
//! Council's plugin (`plugin.setup`), so a long-lived opencode is checked only at its own start.
//! Two starts that find the same dead lock in the same instant can both take it.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::Value;

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::detach;
use crate::env::Env;
use crate::event::Inbound;
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::json::field;
use crate::log::HookLog;
use crate::places::Places;

use super::self_update_install::{self as installing, Handed, NotStaged};

const NAME: &str = "self-update";
/// An attempt at one version is not repeated sooner than this.
const RETRY_AFTER: u64 = 600;
/// The lock is held for the digest check only; older than this, its holder died.
const STALE_LOCK: Duration = Duration::from_secs(60);
const DIGEST_FOR: Duration = Duration::from_secs(5);

/// The files this hook writes in the hooks root. `install-status` and `report-machine` read the
/// status and the log; `install --uninstall` takes every one of them out with Council's tree.
pub const LOG: &str = "self-update.log";
pub const STATUS: &str = ".self-update-status";
pub const ATTEMPT: &str = ".self-update-attempt";
pub const LOCK: &str = ".self-update.lock";
/// The archive an update fetches lies here as `<this><pid>.tar.gz` until its build has run.
pub const FETCHED_ARCHIVE: &str = ".self-update-archive.";

/// Whether `name`, in the hooks root, is a file of this hook's: one of its own, the status on its
/// way to its name (`<status>.<pid>`), or an archive an update left behind.
pub fn is_own_file(name: &str) -> bool {
    [LOG, STATUS, ATTEMPT, LOCK].contains(&name)
        || name.starts_with(&format!("{STATUS}."))
        || name.starts_with(FETCHED_ARCHIVE)
}

/// The files of the install this hook keeps current, all under the hooks root.
struct Install {
    root: PathBuf,
    state: PathBuf,
    lock: PathBuf,
    log: PathBuf,
    status: PathBuf,
    attempt: PathBuf,
}

impl Install {
    fn at(env: &Env) -> Self {
        let root = Places::resolve(env).hooks_root;
        Self {
            state: root.join(".ai-council-hooks-state.json"),
            lock: root.join(LOCK),
            log: root.join(LOG),
            status: root.join(STATUS),
            attempt: root.join(ATTEMPT),
            root,
        }
    }
}

/// What the installer recorded about itself.
struct Recorded {
    version: String,
    base: String,
    mcp_override: String,
    /// The platform of the build installed (`platforms.txt`); its build in the new archive updates.
    program: String,
}

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(_) | Inbound::Empty => log.step(&detach_check()),
    }
    log.end(0);
    0
}

/// The subcommand that does the check, detached by the hook and by a bridge told to.
pub const CHECK: &str = "update-check";

/// Hand the check to a detached copy of this program, and say what came of it.
pub fn detach_check() -> String {
    let program = env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    match detach::spawn(&program, &[CHECK]) {
        Ok(pid) => format!("check detached pid={pid}"),
        Err(error) => format!("check not started: {error}"),
    }
}

/// `council-hooks update-check`: the check itself, its verdict in the status, the computer's report.
pub fn check_service(env: &Env, _args: &[String]) -> i32 {
    let install = Install::at(env);
    let (said, base) = check(env, &install);
    finish(env, &install, &said, &base);
    0
}

/// The verdict of this check, and the Council it was decided against ("" before one is known).
fn check(env: &Env, install: &Install) -> (String, String) {
    let recorded = match recorded(install) {
        Ok(recorded) => recorded,
        Err(said) => return (said, String::new()),
    };
    let base = recorded.base.clone();
    let program = env::current_exe().unwrap_or_default();
    let config = Config::load(env, &config::file_beside(&program));
    if config.value("self_update_enabled", "true") == "false" {
        return (verdict("disabled", ""), base);
    }
    let compared = {
        let Some(_lock) = Lock::take(install) else {
            return (verdict("locked", ""), base);
        };
        compare(install, &config, &recorded)
    };
    let said = match compared {
        Compared::Said(said) => said,
        Compared::Newer(advertised, started) => {
            let update = Update {
                advertised,
                started,
                key: settings_key(env, install),
                recorded,
            };
            write_status(install, &verdict("updating", &update.change()));
            apply(&config, install, &update)
        }
    };
    (said, base)
}

/// The recorded install, or the verdict that says why there is none to keep current.
fn recorded(install: &Install) -> Result<Recorded, String> {
    let text = fs::read_to_string(&install.state).map_err(|_| verdict("not-installed", ""))?;
    let doc: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
    if field(&doc, "mode") != "download" {
        return Err(verdict("link-mode", ""));
    }
    let recorded = Recorded {
        version: field(&doc, "version"),
        base: field(&doc, "download_base"),
        mcp_override: field(&doc, "mcp_url_override"),
        program: field(&doc, "program"),
    };
    if recorded.version.is_empty() || recorded.base.is_empty() {
        return Err(verdict("incomplete-state", ""));
    }
    Ok(recorded)
}

/// What the digest check found: a verdict, or a newer version to install, with when it started.
enum Compared {
    Said(String),
    Newer(String, u64),
}

/// An installer run: the version it should bring, the one it replaces, and what it is handed.
struct Update {
    advertised: String,
    started: u64,
    key: String,
    recorded: Recorded,
}

impl Update {
    fn change(&self) -> String {
        format!(
            "{}->{}",
            short(&self.recorded.version),
            short(&self.advertised)
        )
    }
}

/// The advertised digest against the recorded one; a newer one is marked as being tried.
fn compare(install: &Install, config: &Config, recorded: &Recorded) -> Compared {
    let advertised = match advertised(config, &recorded.base) {
        Ok(digest) => digest,
        Err(verdict) => return Compared::Said(verdict),
    };
    if advertised == recorded.version {
        let _ = fs::remove_file(&install.attempt);
        let version = format!("version={}", short(&advertised));
        return Compared::Said(verdict("up-to-date", &version));
    }
    let now = now();
    if let Some(pending) = pending(install, &advertised, now) {
        return Compared::Said(pending);
    }
    let _ = fs::write(&install.attempt, format!("{advertised} {now} running\n"));
    Compared::Newer(advertised, now)
}

/// The digest Council advertises, or the verdict for one that cannot be read.
fn advertised(config: &Config, base: &str) -> Result<String, String> {
    let url = format!("{base}/agent/ai-council-hooks.tar.gz.sha256");
    let answer =
        Http::new(config)
            .patient()
            .anonymous()
            .get_within(&url, &Budget::unbounded(), DIGEST_FOR);
    let digest: String = match answer {
        Ok(a) if (200..300).contains(&a.status) => a.body,
        _ => String::new(),
    }
    .split_whitespace()
    .collect();
    if digest.is_empty() {
        return Err(verdict("unreachable", &format!("base={base}")));
    }
    let hex = digest.chars().all(|c| matches!(c, '0'..='9' | 'a'..='f'));
    if !hex || digest.len() != 64 {
        return Err(verdict("bad-digest", ""));
    }
    Ok(digest)
}

/// `pending …` when an attempt at this version is younger than `RETRY_AFTER`.
fn pending(install: &Install, advertised: &str, now: u64) -> Option<String> {
    let text = fs::read_to_string(&install.attempt).unwrap_or_default();
    let mut words = text.split_whitespace();
    let (version, started, outcome) = (words.next()?, words.next()?, words.next());
    let started: u64 = started.parse().unwrap_or(0);
    let age = now.saturating_sub(started);
    (version == advertised && age < RETRY_AFTER).then(|| {
        let detail = format!(
            "version={} attempt_age={age}s last_outcome={} retry_in={}s",
            short(advertised),
            outcome.unwrap_or("unknown"),
            RETRY_AFTER - age
        );
        verdict("pending", &detail)
    })
}

/// The key Claude Code's settings hold, else the key file the installer wrote beside the packages.
fn settings_key(env: &Env, install: &Install) -> String {
    let home = env.home().unwrap_or("");
    let settings = Path::new(home).join(".claude").join("settings.json");
    let doc: Value = fs::read_to_string(settings)
        .ok()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or(Value::Null);
    let key = field(&doc, "env.AI_COUNCIL_API_TOKEN");
    if !key.is_empty() {
        return key;
    }
    fs::read_to_string(install.root.join(config::API_KEY_FILE))
        .map(|key| key.trim().to_owned())
        .unwrap_or_default()
}

/// `mkdir` is the lock: atomic everywhere. Released when dropped.
struct Lock(PathBuf);

impl Lock {
    fn take(install: &Install) -> Option<Self> {
        let dir = install.lock.clone();
        if fs::create_dir(&dir).is_ok() {
            return Some(Self(dir));
        }
        let age = fs::metadata(&dir)
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| SystemTime::now().duration_since(t).ok())?;
        if age < STALE_LOCK {
            return None;
        }
        append_log(
            install,
            &format!(
                "took over a lock left {}s ago by a run that never released it",
                age.as_secs()
            ),
        );
        let _ = fs::remove_dir(&dir);
        fs::create_dir(&dir).ok().map(|()| Self(dir))
    }
}

impl Drop for Lock {
    fn drop(&mut self) {
        let _ = fs::remove_dir(&self.0);
    }
}

/// Stage the new version's build, run its install, say what it did.
fn apply(config: &Config, install: &Install, update: &Update) -> String {
    let base = &update.recorded.base;
    let platform = &update.recorded.program;
    let staged = match installing::stage(config, &install.root, base, platform) {
        Ok(staged) => staged,
        Err(NotStaged::Unreachable) => {
            let said = verdict("installer-unreachable", &format!("base={base}"));
            return record(install, update, &said);
        }
        Err(NotStaged::Failed(why)) => {
            return record(install, update, &verdict("update-failed", &why))
        }
    };
    let rc = run_staged(install, update, &staged);
    drop(staged);
    let outcome = installed_outcome(install, rc, update);
    record(install, update, &outcome)
}

/// The staged build's install, said in the log first; its exit code.
fn run_staged(install: &Install, update: &Update, staged: &installing::Staged) -> i32 {
    let (installed, advertised) = (&update.recorded.version, &update.advertised);
    let line = format!(
        "hooks update: {} -> {}",
        short(installed),
        short(advertised)
    );
    append_log(install, &line);
    let handed = Handed {
        root: &install.root,
        base: &update.recorded.base,
        key: &update.key,
        mcp_override: &update.recorded.mcp_override,
        platform: &update.recorded.program,
        log: &install.log,
    };
    installing::install(staged, &handed)
}

/// What the install's exit code and the state it records afterwards say.
fn installed_outcome(install: &Install, rc: i32, update: &Update) -> String {
    append_log(install, &format!("installer exit={rc}"));
    if rc != 0 {
        return verdict("update-failed", &format!("rc={rc}"));
    }
    match recorded(install).map(|r| r.version) {
        Ok(now) if now == update.advertised => verdict("updated", &update.change()),
        now => {
            let detail = format!(
                "advertised={} installed={}",
                short(&update.advertised),
                short(&now.unwrap_or_default())
            );
            verdict("digest-mismatch", &detail)
        }
    }
}

/// The attempt rewritten with its outcome — only while it is still ours: a later start may have
/// begun a newer one.
fn record(install: &Install, update: &Update, said: &str) -> String {
    let text = fs::read_to_string(&install.attempt).unwrap_or_default();
    let mut words = text.split_whitespace();
    let outcome = said.split(' ').next().unwrap_or(said);
    let started = update.started.to_string();
    if words.next() == Some(update.advertised.as_str()) && words.next() == Some(started.as_str()) {
        let line = format!("{} {started} {outcome}\n", update.advertised);
        let _ = fs::write(&install.attempt, line);
    }
    said.to_owned()
}

/// The verdict line, written whole, and the computer's report to the Council it was decided
/// against.
fn finish(env: &Env, install: &Install, said: &str, base: &str) {
    write_status(install, said);
    if base.is_empty() {
        return;
    }
    let Ok(program) = env::current_exe() else {
        return;
    };
    let key = settings_key(env, install);
    let report = [
        ("AI_COUNCIL_URL", base),
        ("AI_COUNCIL_API_TOKEN", key.as_str()),
    ];
    let _ = detach::spawn_with_env(&program, &["report-machine"], &report);
}

/// `last_run=… verdict=…`, through a temporary name and a rename, so a reader never sees half.
fn write_status(install: &Install, said: &str) {
    let line = format!("last_run={} verdict={said}\n", utc_now());
    let partial = install
        .status
        .with_file_name(format!("{STATUS}.{}", std::process::id()));
    if fs::write(&partial, line).is_ok() && fs::rename(&partial, &install.status).is_err() {
        let _ = fs::remove_file(&partial);
    }
}

/// A verdict of `.self-update-status`: its word, then what it is about. Every verdict is made
/// here — `install-status` judges each word one way, and its test reads the words off the calls
/// to this function.
fn verdict(word: &str, detail: &str) -> String {
    if detail.is_empty() {
        word.to_owned()
    } else {
        format!("{word} {detail}")
    }
}

/// One line in `self-update.log`, stamped as `date -u +%FT%TZ` stamps it.
fn append_log(install: &Install, line: &str) {
    append_raw(install, &format!("[{}] {line}\n", utc_now()));
}

fn append_raw(install: &Install, text: &str) {
    use std::io::Write;
    if let Ok(mut out) = crate::log::open_own(&install.log) {
        let _ = out.write_all(text.as_bytes());
        if !text.ends_with('\n') {
            let _ = out.write_all(b"\n");
        }
    }
}

fn short(digest: &str) -> &str {
    digest.get(..12).unwrap_or(digest)
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs())
}

fn utc_now() -> String {
    let shape = time::macros::format_description!("[year]-[month]-[day]T[hour]:[minute]:[second]Z");
    time::OffsetDateTime::now_utc()
        .format(&shape)
        .unwrap_or_default()
}
