//! The hook log lies in the machine's shared `/tmp` and carries what a person typed and read —
//! prompts, file bodies, Council's answers. It is the person's alone: created `0600` whatever the
//! umask, closed to others when an older program left it open, and never written through a link
//! somebody else planted at its name.
//!
//! Where nothing names it, the log lies in the hooks root — the person's own directory, not the
//! machine's shared `/tmp` (owner's decision HK-D17).
//!
//! Each hook runs under `umask 000`, so a log the program creates without a mode of its own comes
//! out `0666` here, not the `0644`/`0664` a usual umask would give.

#![cfg(unix)]

mod support;

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};

use support::Sandbox;

const PROMPT: &str = r#"{"session_id":"s-1","hook_event_name":"UserPromptSubmit","prompt":"hi"}"#;

/// The hooks root the program resolves in `sandbox`: its variable, else under HOME.
fn hooks_root(sandbox: &Sandbox) -> PathBuf {
    match sandbox.var("AI_COUNCIL_HOOKS_ROOT") {
        root if !root.is_empty() => PathBuf::from(root),
        _ => PathBuf::from(sandbox.var("HOME")).join(".claude/hooks"),
    }
}

/// `update-notice` with a notice planted: a hook that writes its log on every call.
fn logging_hook(sandbox: &Sandbox) -> Output {
    let notice = hooks_root(sandbox).join(".ai-council-update-notice");
    fs::create_dir_all(notice.parent().unwrap()).unwrap();
    fs::write(&notice, "replaced: x.sh\n").unwrap();
    let mut command = Command::new("sh");
    command
        .args(["-c", "umask 000; exec \"$0\" \"$@\""])
        .arg(env!("CARGO_BIN_EXE_council-hooks"))
        .args(["--agent", "claude-code", "update-notice"])
        .env_clear()
        .envs(sandbox.vars().iter().map(|(k, v)| (k, v)))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = command.spawn().unwrap();
    use std::io::Write;
    let _ = child.stdin.take().unwrap().write_all(PROMPT.as_bytes());
    let out = child.wait_with_output().unwrap();
    assert_eq!(out.status.code(), Some(0), "{out:?}");
    out
}

fn log_file(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_HOOK_LOG_FILE"))
}

fn rotated(log: &Path) -> PathBuf {
    let mut name = log.as_os_str().to_owned();
    name.push(".1");
    PathBuf::from(name)
}

fn mode(path: &Path) -> u32 {
    fs::symlink_metadata(path).unwrap().permissions().mode() & 0o777
}

fn open_to_others(path: &Path, text: &str) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, text).unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o664)).unwrap();
}

#[test]
fn a_log_the_program_creates_is_the_person_s_alone() {
    let sandbox = Sandbox::new();
    logging_hook(&sandbox);
    let log = log_file(&sandbox);
    assert!(fs::read_to_string(&log).unwrap().contains("] START"));
    assert_eq!(mode(&log), 0o600, "created under umask 000");
}

#[test]
fn a_log_and_its_older_generation_open_to_others_are_closed_on_the_first_write() {
    let sandbox = Sandbox::new();
    let log = log_file(&sandbox);
    open_to_others(&log, "an older program's line\n");
    open_to_others(&rotated(&log), "the generation before it\n");
    logging_hook(&sandbox);
    assert!(fs::read_to_string(&log).unwrap().contains("] START"));
    assert_eq!(mode(&log), 0o600, "the log");
    assert_eq!(mode(&rotated(&log)), 0o600, "the rotated log");
}

#[test]
fn a_log_rolled_aside_stays_closed_and_its_successor_is_born_closed() {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_HOOK_LOG_MAX_BYTES", "10");
    let log = log_file(&sandbox);
    open_to_others(&log, &"x".repeat(20));
    logging_hook(&sandbox);
    assert_eq!(fs::read_to_string(rotated(&log)).unwrap(), "x".repeat(20));
    assert_eq!(mode(&rotated(&log)), 0o600, "the generation rolled aside");
    assert_eq!(mode(&log), 0o600, "the log started after it");
}

/// On macOS nothing in the kernel stops another user from planting `/tmp/ai-council-hooks.log` as a
/// link to a file of the person's own (`~/.zshrc`); following it would append prompts there.
#[test]
fn a_link_planted_at_the_log_s_name_is_not_followed() {
    let sandbox = Sandbox::new();
    let log = log_file(&sandbox);
    let target = sandbox.path().join("persons-own-file");
    fs::write(&target, "untouched\n").unwrap();
    fs::create_dir_all(log.parent().unwrap()).unwrap();
    std::os::unix::fs::symlink(&target, &log).unwrap();
    logging_hook(&sandbox);
    assert_eq!(fs::read_to_string(&target).unwrap(), "untouched\n");
}

/// The log's place as the program names it to a person or a smoke leg: `council-hooks place log`.
fn place_of_the_log(sandbox: &Sandbox) -> PathBuf {
    let out = sandbox.program(&["place", "log"]);
    assert_eq!(out.status.code(), Some(0), "{out:?}");
    PathBuf::from(support::stdout(&out).trim())
}

#[test]
fn with_nothing_naming_it_the_log_lies_in_the_hooks_root() {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_HOOK_LOG_FILE", "");
    logging_hook(&sandbox);
    let log = PathBuf::from(sandbox.var("HOME")).join(".claude/hooks/ai-council-hooks.log");
    assert!(fs::read_to_string(&log).unwrap().contains("] START"));
    assert_eq!(mode(&log), 0o600);
    assert_eq!(place_of_the_log(&sandbox), log);
}

#[test]
fn a_hooks_root_moved_by_its_variable_takes_the_log_with_it() {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_HOOK_LOG_FILE", "");
    let root = sandbox.path().join("elsewhere");
    sandbox.set("AI_COUNCIL_HOOKS_ROOT", &root.display().to_string());
    logging_hook(&sandbox);
    let log = root.join("ai-council-hooks.log");
    assert!(fs::read_to_string(&log).unwrap().contains("] START"));
    assert_eq!(place_of_the_log(&sandbox), log);
}

#[test]
fn a_log_named_by_its_variable_stays_where_it_is_named() {
    let sandbox = Sandbox::new();
    assert_eq!(place_of_the_log(&sandbox), log_file(&sandbox));
}
