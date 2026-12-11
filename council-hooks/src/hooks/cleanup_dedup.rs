//! `cleanup-dedup` (session start and end, injected-shaped): bounds the hooks' state, as
//! `cleanup-dedup.sh` did. When a session ENDS its own directory is dropped; every run sweeps the
//! sessions abandoned two hours ago (`crate::purge`, which rescues delivery reports first).
//!
//! Only the end of a session drops its own state. A session start also comes on a compaction, a
//! resume or a `/clear` with the id of the conversation that is still running, and purging there
//! would wipe the live session's gate, dedup and checkpoint mid-task; any other event the hook is
//! registered on only sweeps. A new session needs no purge: its directory is keyed by a new id.
//!
//! It prints nothing — a session start's output reaches the model — and always exits 0.
//!
//! What it does not do: sweep on an agent that hands a hook no session event; that agent's
//! sessions are swept by another agent's session start, or stay in the temporary directory.

use crate::event::{Inbound, Moment};
use crate::hook::{read_stdin, Hook};
use crate::log::HookLog;
use crate::places::Places;
use crate::purge;

const NAME: &str = "cleanup-dedup";

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    let root = Places::resolve(hook.env).state_root;
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) if event.moment == Moment::SessionEnd => {
            purge_own(&root, &log, &event.session_id);
            sweep(&root, &log);
        }
        Inbound::Event(event) => {
            sweep(&root, &log);
            log.step(&format!(
                "{} — swept abandoned sessions, kept live state",
                event.name
            ));
        }
        Inbound::Empty => sweep(&root, &log),
    }
    log.end(0);
    0
}

fn purge_own(root: &std::path::Path, log: &HookLog, session: &str) {
    let what = if purge::purge_session(root, session) {
        "purged"
    } else {
        "kept (not a session, or a report did not move)"
    };
    log.step(&format!("session state {what} for {}", shown(session)));
}

fn sweep(root: &std::path::Path, log: &HookLog) {
    let swept = purge::sweep_abandoned(root);
    if swept.removed + swept.kept_for_reports > 0 {
        log.step(&format!(
            "swept {} abandoned session(s); {} kept for a report that did not move; {} end(s) filed \
             for the next telemetry send",
            swept.removed, swept.kept_for_reports, swept.ended
        ));
    }
}

fn shown(session: &str) -> &str {
    if session.is_empty() {
        "nosession"
    } else {
        session
    }
}
