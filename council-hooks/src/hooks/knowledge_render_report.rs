//! `knowledge-render-report` (at the end of a turn, fire-and-forget): send the render reports a reader
//! has received — the files `context.sh` filed in `<session>/render-outbox` and `deliver-to-agent.sh`
//! promoted there — each as it stands, to `/api/v1/telemetry/hook-events`, as
//! `knowledge-render-report.sh` did. The body is the renderer's own: nothing here reads or rebuilds it.
//!
//! Before the outbox is read, reports nobody will send are taken in: a batch a sender left untouched
//! for 10 minutes (it died between the claim and its last POST), a report another session left
//! unsent for an hour (moved to `orphaned-render-outbox/<session>-<name>`, as `hook_purge_session_state`
//! moves a closed session's), and everything in `orphaned-render-outbox`. The outbox is claimed by a
//! rename to `render-sending-<pid>-<time>`, so a report filed meanwhile goes out at the next turn.
//! A detached copy — `council-hooks --agent <id> knowledge-render-report --send <batch> <outbox>` —
//! POSTs each report and deletes it only on a 2xx, appends each answer to `<session>/render-report.log`,
//! and returns what is left to the outbox.
//!
//! What it does not do: send a parked report (`render-parked/`, not yet read), or file one — the
//! renderer does; know whether the reader saw the whole text, only that it was printed.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::detach;
use crate::env::Env;
use crate::event::Inbound;
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::log::HookLog;
use crate::places::Places;
use crate::reanalysis::touched_within;
use crate::state;

const NAME: &str = "knowledge-render-report";
const OUTBOX: &str = "render-outbox";
const ORPHANED: &str = state::RENDER_OUTBOX;
const SENDING: &str = "render-sending-";
/// A claimed batch untouched this long is a sender that died (`RENDER_BATCH_STALE_MIN`).
const BATCH_STALE: Duration = Duration::from_secs(10 * 60);
/// Another session's report unsent this long is stranded (`RENDER_STRANDED_STALE_MIN`).
const STRANDED_STALE: Duration = Duration::from_secs(60 * 60);
/// One report's POST, as the bash hook's `curl --max-time 8`.
const SEND_FOR: Duration = Duration::from_secs(8);

pub fn run(hook: &Hook, args: &[String]) -> i32 {
    if args.first().map(String::as_str) == Some("--send") {
        return send(hook.env, &args[1..]);
    }
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) if event.session_id.is_empty() => {
            log.step("no session id in payload");
        }
        Inbound::Event(event) => hand_off(hook, &log, &event.session_id),
        Inbound::Empty => log.step("no payload"),
    }
    log.end(0);
    0
}

fn hand_off(hook: &Hook, log: &HookLog, session: &str) {
    let root = Places::resolve(hook.env).state_root;
    let Ok(dir) = state::ensure_session_dir(&root, session) else {
        return log.step(&format!(
            "the session directory could not be made session={session}"
        ));
    };
    let outbox = dir.join(OUTBOX);
    take_in(&root, &dir, session, log);
    if files_in(&outbox).is_empty() {
        return log.step(&format!("nothing to report session={session}"));
    }
    let batch = dir.join(format!("{SENDING}{}-{}", std::process::id(), now()));
    if fs::rename(&outbox, &batch).is_err() {
        return log.step(&format!(
            "could not claim the outbox — leaving it for the next Stop session={session}"
        ));
    }
    let program = env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    if !has_key(hook.env, &program) {
        give_back(&batch, &outbox);
        return log.step(&format!(
            "no auth token, render reports left for the next Stop session={session}"
        ));
    }
    match start(&program, &hook.agent.id, &batch, &outbox) {
        Ok(_) => log.step(&format!("sending render reports for session={session}")),
        Err(error) => log.step(&format!(
            "the reports could not be sent: {error} session={session}"
        )),
    }
}

/// The detached copy that sends `batch` and returns what is left of it to `outbox`.
fn start(program: &Path, agent: &str, batch: &Path, outbox: &Path) -> std::io::Result<u32> {
    let (batch, out) = (batch.display().to_string(), outbox.display().to_string());
    detach::spawn(program, &["--agent", agent, NAME, "--send", &batch, &out])
}

fn has_key(env: &Env, program: &Path) -> bool {
    Config::load(env, &config::file_beside(program))
        .token
        .is_some()
}

/// The reports nobody else will send, brought into this session's outbox.
fn take_in(root: &Path, dir: &Path, session: &str, log: &HookLog) {
    let outbox = dir.join(OUTBOX);
    for batch in dirs_in(dir).iter().filter(|d| is_batch(d)) {
        if !touched_within(batch, BATCH_STALE) {
            give_back(batch, &outbox);
            log.step(&format!(
                "reclaimed an abandoned batch: {} session={session}",
                file_name(batch)
            ));
        }
    }
    let orphaned = root.join(ORPHANED);
    rescue_stranded(root, session, &orphaned);
    let adopted = move_all(&orphaned, &outbox);
    if adopted > 0 {
        log.step(&format!(
            "adopted {adopted} report(s) orphaned by a closed session session={session}"
        ));
    }
    let _ = fs::remove_dir(&orphaned);
}

/// Other sessions' reports left unsent for an hour, moved to `orphaned`, named by their session.
fn rescue_stranded(root: &Path, own: &str, orphaned: &Path) {
    for dir in dirs_in(root) {
        let owner = file_name(&dir);
        if owner == own || !state::is_session_name(&owner) {
            continue;
        }
        for report in files_in(&dir.join(OUTBOX)) {
            if touched_within(&report, STRANDED_STALE) {
                continue;
            }
            let _ = fs::create_dir_all(orphaned);
            let _ = fs::rename(
                &report,
                orphaned.join(format!("{owner}-{}", file_name(&report))),
            );
        }
    }
}

fn is_batch(dir: &Path) -> bool {
    file_name(dir).starts_with(SENDING)
}

/// Every report of `from` moved into `to`; how many moved.
fn move_all(from: &Path, to: &Path) -> usize {
    let reports = files_in(from);
    if !reports.is_empty() {
        let _ = fs::create_dir_all(to);
    }
    reports
        .iter()
        .filter(|r| fs::rename(r, to.join(file_name(r))).is_ok())
        .count()
}

/// A batch's reports back in the outbox — which stands afterwards, as the bash sender's `mkdir -p`
/// left it — and the batch gone.
fn give_back(batch: &Path, outbox: &Path) {
    let _ = fs::create_dir_all(outbox);
    move_all(batch, outbox);
    let _ = fs::remove_dir(batch);
}

/// The `*.json` files of `dir`, sorted; none when it cannot be read.
fn files_in(dir: &Path) -> Vec<PathBuf> {
    let mut found: Vec<PathBuf> = entries(dir)
        .into_iter()
        .filter(|p| p.is_file() && p.extension().is_some_and(|e| e == "json"))
        .collect();
    found.sort();
    found
}

fn dirs_in(dir: &Path) -> Vec<PathBuf> {
    entries(dir).into_iter().filter(|p| p.is_dir()).collect()
}

fn entries(dir: &Path) -> Vec<PathBuf> {
    fs::read_dir(dir)
        .map(|it| it.flatten().map(|e| e.path()).collect())
        .unwrap_or_default()
}

fn file_name(path: &Path) -> String {
    path.file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default()
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs())
}

/// The detached copy: each report POSTed as it stands, deleted only on a 2xx; the rest go back.
fn send(env: &Env, args: &[String]) -> i32 {
    let [batch, outbox] = args else {
        return 2;
    };
    let (batch, outbox) = (Path::new(batch), Path::new(outbox));
    let program = env::current_exe().unwrap_or_default();
    let config = Config::load(env, &config::file_beside(&program));
    let http = Http::new(&config).patient();
    let url = format!("{}/api/v1/telemetry/hook-events", config.api_url);
    let answers = batch.parent().map(|dir| dir.join("render-report.log"));
    for report in files_in(batch) {
        let body = fs::read_to_string(&report).unwrap_or_default();
        let answer = http.post_json_within(&url, &body, &Budget::unbounded(), SEND_FOR);
        let (took, said) = match answer {
            Ok(a) => ((200..300).contains(&a.status), a.body),
            Err(failure) => (false, format!("{failure:?}")),
        };
        if let Some(log) = &answers {
            append(log, &said);
        }
        if took {
            let _ = fs::remove_file(&report);
        }
    }
    give_back(batch, outbox);
    0
}

fn append(log: &Path, line: &str) {
    use std::io::Write;
    if let Ok(mut out) = fs::OpenOptions::new().create(true).append(true).open(log) {
        let _ = writeln!(out, "{line}");
    }
}
