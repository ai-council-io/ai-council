//! `self-update` run as an agent runs it at a session's start, from where an install puts the
//! program (`<hooks root>/ai-council-bin/council-hooks`): the hook leaves at once and a detached copy
//! does the work — every verdict `self-update.sh` wrote, the lock and the attempt record that keep
//! two starts from running two installs, the hooks archive fetched from a stand-in Council, this
//! install's build taken out of it and its `install` run with the settings' key (no bash, no
//! `/install-hooks.sh`: HK-D16), and `.self-update-status` saying what it did.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::json;
use support::council::Council;
use support::Sandbox;

const OLD: &str = "1111111111111111111111111111111111111111111111111111111111111111";
const NEW: &str = "2222222222222222222222222222222222222222222222222222222222222222";
const DIGEST: &str = "GET /agent/ai-council-hooks.tar.gz.sha256 ";
const ARCHIVE: &str = "GET /agent/ai-council-hooks.tar.gz ";
/// What an update fetched before HK-D16 and must not fetch any more.
const BASH_INSTALLER: &str = "GET /install-hooks.sh ";
/// The platform the stand-in install was made with, and the one build the stand-in archive carries.
const PLATFORM: &str = "linux-x86_64";
const START: &str =
    r#"{"session_id":"s-update","hook_event_name":"SessionStart","source":"startup"}"#;

fn hooks(sandbox: &Sandbox) -> PathBuf {
    Path::new(&sandbox.var("HOME")).join(".claude/hooks")
}

/// The program where the installer puts it, and the conventions directory beside it.
fn installed_program(sandbox: &Sandbox) -> PathBuf {
    let bin = hooks(sandbox).join("ai-council-bin");
    fs::create_dir_all(&bin).unwrap();
    fs::create_dir_all(hooks(sandbox).join("ai-council-conventions")).unwrap();
    let program = bin.join("council-hooks");
    support::copy_program(&program);
    program
}

fn state(sandbox: &Sandbox, mode: &str, version: &str, base: &str) {
    state_of(sandbox, mode, version, base, PLATFORM);
}

fn state_of(sandbox: &Sandbox, mode: &str, version: &str, base: &str, program: &str) {
    let doc = json!({"mode": mode, "version": version, "download_base": base,
                     "mcp_url_override": "", "program": program});
    fs::create_dir_all(hooks(sandbox)).unwrap();
    fs::write(
        hooks(sandbox).join(".ai-council-hooks-state.json"),
        doc.to_string(),
    )
    .unwrap();
}

/// The build a stand-in archive carries for `PLATFORM`: records the key, address, hooks root and
/// arguments it was run with and where it ran from, then writes the new version, as `install` does.
fn stand_in_build(sandbox: &Sandbox, exit: u8) -> String {
    let seen = sandbox.path().join("installer-saw");
    let args = sandbox.path().join("installer-args");
    let state = hooks(sandbox).join(".ai-council-hooks-state.json");
    format!(
        "#!/bin/sh\n\
         printf '%s %s %s\\n' \"$AI_COUNCIL_API_TOKEN\" \"$AI_COUNCIL_URL\" \"$AI_COUNCIL_HOOKS_ROOT\" > {seen:?}\n\
         printf '%s\\n%s\\n' \"$0\" \"$*\" > {args:?}\n\
         printf '{{\"mode\":\"download\",\"version\":\"{NEW}\",\"download_base\":\"%s\"}}' \"$AI_COUNCIL_URL\" > {state:?}\n\
         echo installer ran\nexit {exit}\n"
    )
}

/// A hooks archive as the recipe lays it out, carrying `build` for `PLATFORM` alone.
fn archive_with(sandbox: &Sandbox, build: &str) -> Vec<u8> {
    let recipe = sandbox.path().join("recipe");
    let dir = recipe.join("ai-council-builds").join(PLATFORM);
    fs::create_dir_all(&dir).unwrap();
    fs::write(dir.join("council-hooks"), build).unwrap();
    let made = Command::new("chmod")
        .arg("755")
        .arg(dir.join("council-hooks"))
        .status();
    assert!(made.unwrap().success());
    let out = sandbox.path().join("recipe.tar.gz");
    let packed = Command::new("tar")
        .arg("czf")
        .arg(&out)
        .arg("-C")
        .arg(&recipe)
        .arg("ai-council-builds")
        .status()
        .unwrap();
    assert!(packed.success());
    let bytes = fs::read(&out).unwrap();
    fs::remove_dir_all(&recipe).unwrap();
    bytes
}

/// A Council advertising `NEW` and serving an archive whose build exits `exit`.
fn council_with_new_version(sandbox: &Sandbox, exit: u8) -> (Council, String) {
    let archive = archive_with(sandbox, &stand_in_build(sandbox, exit));
    Council::serve_bytes(&[(DIGEST, NEW.as_bytes()), (ARCHIVE, &archive)])
}

/// A HOME whose Claude Code settings hold Council's key, and a hook environment holding another
/// token — the chat's, which must never reach the installer.
fn sandbox() -> Sandbox {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_API_TOKEN", "the-chat-s-short-token");
    let settings = Path::new(&sandbox.var("HOME")).join(".claude/settings.json");
    fs::create_dir_all(settings.parent().unwrap()).unwrap();
    let doc = json!({"env": {"AI_COUNCIL_API_TOKEN": "the-settings-key"}});
    fs::write(settings, doc.to_string()).unwrap();
    sandbox
}

fn start(sandbox: &Sandbox, program: &Path) {
    let done = sandbox.hook_at(program, &["--agent", "claude-code", "self-update"], START);
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    assert!(
        done.stdout.is_empty(),
        "a fire-and-forget hook prints nothing"
    );
}

fn status(sandbox: &Sandbox) -> String {
    fs::read_to_string(hooks(sandbox).join(".self-update-status")).unwrap_or_default()
}

/// The status, waited for until it holds `verdict`: the detached copy writes it after the hook.
fn status_says(sandbox: &Sandbox, verdict: &str) -> String {
    let deadline = Instant::now() + Duration::from_secs(15);
    while Instant::now() < deadline {
        let said = status(sandbox);
        if said.contains(&format!("verdict={verdict}")) {
            return said;
        }
        thread::sleep(Duration::from_millis(50));
    }
    panic!("the status never said {verdict}: {:?}", status(sandbox));
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
}

#[test]
fn a_machine_with_nothing_installed_says_so() {
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    start(&sandbox, &program);
    status_says(&sandbox, "not-installed");
}

#[test]
fn a_checkout_is_left_to_git() {
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "link", OLD, "http://127.0.0.1:1");
    start(&sandbox, &program);
    status_says(&sandbox, "link-mode");
}

#[test]
fn the_hook_leaves_before_a_council_that_does_not_answer_is_given_up_on() {
    // Bound and never accepted: the kernel takes the request and no answer ever comes, so the
    // digest check waits out its 5 s. No agent but Claude Code runs a hook in the background.
    let silent = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", silent.local_addr().unwrap());
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    let began = Instant::now();
    start(&sandbox, &program);
    let waited = began.elapsed();
    assert!(
        waited < Duration::from_secs(2),
        "the hook waited {waited:?}"
    );
    status_says(&sandbox, "unreachable");
}

#[test]
fn the_same_version_is_up_to_date_and_its_attempt_goes() {
    let (_council, url) = Council::serve(&[(DIGEST, OLD)]);
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    let attempt = hooks(&sandbox).join(".self-update-attempt");
    fs::write(&attempt, format!("{OLD} 1 updated\n")).unwrap();
    start(&sandbox, &program);
    status_says(&sandbox, "up-to-date version=111111111111");
    assert!(!attempt.exists());
}

#[test]
fn a_new_version_is_installed_with_the_settings_key() {
    let sandbox = sandbox();
    let (council, url) = council_with_new_version(&sandbox, 0);
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    start(&sandbox, &program);
    let said = status_says(&sandbox, "updated");
    assert!(said.contains("111111111111->222222222222"), "{said}");
    let saw = fs::read_to_string(sandbox.path().join("installer-saw")).unwrap();
    let root = hooks(&sandbox);
    assert_eq!(
        saw.trim(),
        format!("the-settings-key {url} {}", root.display()),
        "never the chat's token"
    );
    the_attempt_and_the_log_say_updated(&sandbox);
    let asked = council.asked();
    let count = |prefix: &str| asked.iter().filter(|a| a.line.starts_with(prefix)).count();
    assert_eq!(count(ARCHIVE), 1);
    assert_eq!(
        count(BASH_INSTALLER),
        0,
        "the update runs the program, not bash"
    );
    no_key_reached(&asked);
}

#[test]
fn the_new_version_s_own_build_installs_from_the_archive_it_came_in() {
    let sandbox = sandbox();
    let (_council, url) = council_with_new_version(&sandbox, 0);
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    start(&sandbox, &program);
    status_says(&sandbox, "updated");
    let ran = fs::read_to_string(sandbox.path().join("installer-args")).unwrap();
    let (from, args) = ran.trim_end().split_once('\n').unwrap();
    let bin = hooks(&sandbox).join("ai-council-bin");
    assert!(
        Path::new(from).parent() == Some(bin.as_path()),
        "the build runs beside the program, where a noexec /tmp cannot stop it: {from}"
    );
    let words: Vec<&str> = args.split(' ').collect();
    assert_eq!(words[..2], ["install", "--archive"], "{args}");
    assert_eq!(
        words[3..],
        ["--from", url.as_str(), "--program", PLATFORM],
        "{args}"
    );
    assert!(
        !Path::new(words[2]).exists(),
        "the downloaded archive was left behind"
    );
    assert!(
        !Path::new(from).exists(),
        "the staged build was left behind"
    );
}

#[test]
fn a_platform_the_new_archive_does_not_carry_is_named_and_nothing_runs() {
    let sandbox = sandbox();
    let (_council, url) = council_with_new_version(&sandbox, 0);
    let program = installed_program(&sandbox);
    state_of(&sandbox, "download", OLD, &url, "linux-aarch64-musl");
    start(&sandbox, &program);
    let said = status_says(&sandbox, "update-failed");
    assert!(
        said.contains("no-build platform=linux-aarch64-musl"),
        "{said}"
    );
    assert!(!sandbox.path().join("installer-saw").exists());
}

/// The digest and the installer are files Council serves to anyone; curl fetched them without a key.
/// The computer's report is the person's own record and goes under their key.
fn no_key_reached(asked: &[support::council::Asked]) {
    let keyed: Vec<_> = asked
        .iter()
        .filter(|a| !a.auth.is_empty() && !a.line.starts_with("PUT /api/v1/profile/machines/"))
        .map(|a| &a.line)
        .collect();
    assert!(
        keyed.is_empty(),
        "public files are fetched without a key, as curl did: {keyed:?}"
    );
}

fn the_attempt_and_the_log_say_updated(sandbox: &Sandbox) {
    let attempt = fs::read_to_string(hooks(sandbox).join(".self-update-attempt")).unwrap();
    assert!(
        attempt.starts_with(NEW) && attempt.trim_end().ends_with("updated"),
        "{attempt}"
    );
    let log = fs::read_to_string(hooks(sandbox).join("self-update.log")).unwrap();
    assert!(
        log.contains("hooks update: 111111111111 -> 222222222222"),
        "{log}"
    );
    assert!(
        log.contains("installer ran") && log.contains("installer exit=0"),
        "{log}"
    );
}

#[test]
fn an_installer_that_fails_or_records_another_version_says_so() {
    let sandbox = sandbox();
    let (_council, url) = council_with_new_version(&sandbox, 3);
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    start(&sandbox, &program);
    status_says(&sandbox, "update-failed rc=3");

    let other = sandbox_without_settings();
    let archive = archive_with(&other, "#!/bin/sh\nexit 0\n");
    let (_council, url) = Council::serve_bytes(&[(DIGEST, NEW.as_bytes()), (ARCHIVE, &archive)]);
    let program = installed_program(&other);
    state(&other, "download", OLD, &url);
    start(&other, &program);
    status_says(&other, "digest-mismatch");
}

fn sandbox_without_settings() -> Sandbox {
    Sandbox::new()
}

/// A Council that advertises `NEW` and then drops every connection unanswered, as one that goes
/// down between the digest and the installer does.
fn council_gone_after_the_digest() -> String {
    use std::io::{Read, Write};
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    thread::spawn(move || {
        let mut first = true;
        for mut stream in listener.incoming().flatten() {
            let mut buf = [0u8; 4096];
            let _ = stream.read(&mut buf);
            if first {
                let reply = format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: 64\r\nConnection: close\r\n\r\n{NEW}"
                );
                let _ = stream.write_all(reply.as_bytes());
                first = false;
            }
        }
    });
    url
}

#[test]
fn an_unreachable_installer_is_named() {
    let sandbox = sandbox();
    let url = council_gone_after_the_digest();
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    start(&sandbox, &program);
    status_says(&sandbox, "installer-unreachable");
}

#[test]
fn an_attempt_at_this_version_younger_than_the_window_is_pending() {
    let (council, url) = Council::serve(&[(DIGEST, NEW)]);
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    let attempt = format!("{NEW} {} update-failed\n", now() - 30);
    fs::write(hooks(&sandbox).join(".self-update-attempt"), attempt).unwrap();
    start(&sandbox, &program);
    let said = status_says(&sandbox, "pending");
    assert!(said.contains("last_outcome=update-failed"), "{said}");
    thread::sleep(Duration::from_millis(300));
    let installers = council
        .asked()
        .iter()
        .filter(|a| a.line.starts_with(ARCHIVE))
        .count();
    assert_eq!(installers, 0, "no second installer inside the window");
}

#[test]
fn a_held_lock_answers_locked_and_a_dead_one_is_taken_over() {
    let (_council, url) = Council::serve(&[(DIGEST, OLD)]);
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    let lock = hooks(&sandbox).join(".self-update.lock");
    fs::create_dir_all(&lock).unwrap();
    start(&sandbox, &program);
    status_says(&sandbox, "locked");
    let aged = Command::new("touch")
        .args(["-d", "2 minutes ago"])
        .arg(&lock)
        .status()
        .unwrap();
    assert!(aged.success());
    start(&sandbox, &program);
    status_says(&sandbox, "up-to-date");
    assert!(!lock.exists(), "the lock is released");
}

#[test]
fn the_switch_in_config_turns_it_off() {
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, "http://127.0.0.1:1");
    let config = hooks(&sandbox).join("ai-council-conventions/config.json");
    fs::write(config, r#"{"self_update_enabled": false}"#).unwrap();
    start(&sandbox, &program);
    status_says(&sandbox, "disabled");
}

#[test]
fn an_unreachable_council_or_a_bad_digest_is_named() {
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, "http://127.0.0.1:1");
    start(&sandbox, &program);
    status_says(&sandbox, "unreachable base=http://127.0.0.1:1");
    let (_council, url) = Council::serve(&[(DIGEST, "not-a-digest")]);
    state(&sandbox, "download", OLD, &url);
    start(&sandbox, &program);
    status_says(&sandbox, "bad-digest");
}

#[test]
fn the_computer_reports_to_council_after_a_verdict() {
    let (council, url) = Council::serve(&[(DIGEST, OLD)]);
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    start(&sandbox, &program);
    let report = council
        .wait_for("PUT /api/v1/profile/machines/")
        .expect("the detached copy of the program reports the computer");
    assert_eq!(report.auth, "Bearer the-settings-key");
    let body: serde_json::Value = serde_json::from_str(&report.body).unwrap();
    assert!(
        body["self_update"]
            .as_str()
            .unwrap()
            .contains(" verdict=up-to-date"),
        "{body}"
    );
}

/// The key the stand-in installer was handed, waited for: the detached copy runs it.
fn key_the_installer_got(sandbox: &Sandbox) -> String {
    let (_council, url) = council_with_new_version(sandbox, 0);
    let program = installed_program(sandbox);
    state(sandbox, "download", OLD, &url);
    start(sandbox, &program);
    status_says(sandbox, "updated");
    let saw = fs::read_to_string(sandbox.path().join("installer-saw")).unwrap();
    saw.split(' ').next().unwrap_or("").to_owned()
}

#[test]
fn with_no_stored_key_the_chat_s_token_still_does_not_travel() {
    let mut bare = Sandbox::new();
    bare.set("AI_COUNCIL_API_TOKEN", "the-chat-s-short-token");
    assert_eq!(key_the_installer_got(&bare), "");

    let mut kept = Sandbox::new();
    kept.set("AI_COUNCIL_API_TOKEN", "the-chat-s-short-token");
    fs::create_dir_all(hooks(&kept)).unwrap();
    fs::write(
        hooks(&kept).join(".ai-council-api-key"),
        "the-installer-s-key\n",
    )
    .unwrap();
    assert_eq!(
        key_the_installer_got(&kept),
        "the-installer-s-key",
        "the key file the installer wrote"
    );
}

/// The update's log lies in the person's hooks root, which others may enter (`~/.claude` is often
/// `775`): it is the person's alone, as the hook log is (`log::open_own`).
#[cfg(unix)]
#[test]
fn the_update_s_log_is_closed_to_others() {
    use std::os::unix::fs::PermissionsExt;
    let sandbox = sandbox();
    let (_council, url) = council_with_new_version(&sandbox, 0);
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    let log = hooks(&sandbox).join("self-update.log");
    fs::write(&log, "an older line\n").unwrap();
    fs::set_permissions(&log, fs::Permissions::from_mode(0o664)).unwrap();
    start(&sandbox, &program);
    status_says(&sandbox, "updated");
    the_attempt_and_the_log_say_updated(&sandbox);
    let mode = fs::metadata(&log).unwrap().permissions().mode() & 0o777;
    assert_eq!(mode, 0o600);
}

#[test]
fn a_log_that_cannot_be_opened_does_not_cancel_the_installer() {
    let sandbox = sandbox();
    fs::create_dir_all(hooks(&sandbox).join("self-update.log")).unwrap();
    assert_eq!(key_the_installer_got(&sandbox), "the-settings-key");
}

#[test]
fn a_failed_attempt_is_retried_once_it_is_old() {
    let sandbox = sandbox();
    let (_council, url) = council_with_new_version(&sandbox, 0);
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    let old = format!("{NEW} {} update-failed\n", now() - 86_400);
    fs::write(hooks(&sandbox).join(".self-update-attempt"), old).unwrap();
    start(&sandbox, &program);
    status_says(&sandbox, "updated");
}

#[test]
fn a_new_release_is_installed_even_while_an_attempt_at_another_is_fresh() {
    let sandbox = sandbox();
    let (_council, url) = council_with_new_version(&sandbox, 0);
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    let fresh = format!("{} {} update-failed\n", "3".repeat(64), now() - 5);
    fs::write(hooks(&sandbox).join(".self-update-attempt"), fresh).unwrap();
    start(&sandbox, &program);
    status_says(&sandbox, "updated");
}

#[test]
fn switched_off_it_does_not_ask_council() {
    let (council, url) = Council::serve(&[(DIGEST, NEW)]);
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    let config = hooks(&sandbox).join("ai-council-conventions/config.json");
    fs::write(config, r#"{"self_update_enabled": false}"#).unwrap();
    start(&sandbox, &program);
    status_says(&sandbox, "disabled");
    thread::sleep(Duration::from_millis(300));
    let digests = council
        .asked()
        .iter()
        .filter(|a| a.line.starts_with(DIGEST))
        .count();
    assert_eq!(digests, 0, "a switched-off update asks Council nothing");
}

#[test]
fn a_link_mode_start_reports_to_no_one() {
    let (council, url) = Council::serve(&[(DIGEST, OLD)]);
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "link", "", &url);
    start(&sandbox, &program);
    status_says(&sandbox, "link-mode");
    // The report would be detached; its absence is provable only by waiting it out.
    thread::sleep(Duration::from_secs(2));
    assert!(
        !council
            .asked()
            .iter()
            .any(|a| a.line.starts_with("PUT /api/v1/profile/machines/")),
        "a link-mode machine reports at install, never from a session's start"
    );
}

#[test]
fn the_status_is_replaced_whole_never_emptied_on_the_way() {
    use std::io::Read;
    let (_council, url) = Council::serve(&[(DIGEST, OLD)]);
    let sandbox = sandbox();
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    let status_file = hooks(&sandbox).join(".self-update-status");
    fs::write(&status_file, "last_run=earlier verdict=earlier\n").unwrap();
    let mut held = fs::File::open(&status_file).unwrap();
    start(&sandbox, &program);
    status_says(&sandbox, "up-to-date");
    let mut text = String::new();
    held.read_to_string(&mut text).unwrap();
    assert_eq!(
        text, "last_run=earlier verdict=earlier\n",
        "rewritten in place: a reader can catch it empty"
    );
    let left: Vec<_> = fs::read_dir(hooks(&sandbox))
        .unwrap()
        .flatten()
        .filter(|e| {
            e.file_name()
                .to_string_lossy()
                .starts_with(".self-update-status.")
        })
        .collect();
    assert!(left.is_empty(), "{left:?}");
}

/// The bridge an agent without Council's hooks starts — Claude Desktop, Zed, Warp, Kiro, Copilot
/// (HK-D21): `mcp-bridge --self-update`, client gone at once. The check the hook hands over runs
/// all the same, detached, so it outlives the bridge.
fn bridge(sandbox: &Sandbox, program: &Path, args: &[&str]) {
    let done = sandbox.hook_at(program, args, "");
    assert_eq!(done.status.code(), Some(0), "{done:?}");
    assert!(
        done.stdout.is_empty(),
        "a client that said nothing hears nothing"
    );
}

#[test]
fn a_bridge_told_to_keeps_the_install_current() {
    let (_council, url) = Council::serve(&[(DIGEST, OLD)]);
    let mut sandbox = sandbox();
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    bridge(&sandbox, &program, &["mcp-bridge", "--self-update"]);
    status_says(&sandbox, "up-to-date version=111111111111");
}

#[test]
fn a_bridge_not_told_to_leaves_the_install_to_the_hooks() {
    // An agent with Council's hooks checks at its session's start; a second check from its bridge in
    // the same instant would find the lock held and leave `locked` as the last word.
    let (_council, url) = Council::serve(&[(DIGEST, OLD)]);
    let mut sandbox = sandbox();
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    let program = installed_program(&sandbox);
    state(&sandbox, "download", OLD, &url);
    bridge(&sandbox, &program, &["mcp-bridge"]);
    let deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline {
        assert_eq!(
            status(&sandbox),
            "",
            "a bridge not told to checked the install"
        );
        thread::sleep(Duration::from_millis(100));
    }
}
