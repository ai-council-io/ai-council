//! `doc-reminder` (prompt event, injected): one line asking the agent to record what it changed, as
//! `doc-reminder.sh` said it — when the project's git tree has a change the exclude pattern does not
//! cover (`git::changed_files`), at most once in ten minutes per session (`<session>/doc-reminder`,
//! written and read by this hook only).
//!
//! It says nothing on a prompt event that only continues a turn (`Moment::Continuation`: Qwen Code
//! runs its prompt event again before each model request of a turn), and where the agent's dialect
//! has no channel to the model on the event — and then the ten minutes are not spent.
//!
//! What it does not do: say WHAT changed or whether it was already recorded — it reads git only.

use std::fs;
use std::io::{self, Write};
use std::path::Path;
use std::time::{Duration, SystemTime};

use crate::config::{self, Config};
use crate::event::{Event, Inbound, Moment, Reply};
use crate::hook::{read_stdin, Hook};
use crate::log::HookLog;
use crate::places::Places;
use crate::{git, project, state};

const NAME: &str = "doc-reminder";
const MARKER: &str = "doc-reminder";
const QUIET_FOR: Duration = Duration::from_secs(10 * 60);
const REMINDER: &str =
    "After completing current task, store knowledge in AI Council (store_knowledge tool).";

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => {
            log.input(&payload);
            remind(hook, &log, &event);
        }
        Inbound::Empty => log.step("no payload — nothing to remind about"),
    }
    log.end(0);
    0
}

fn remind(hook: &Hook, log: &HookLog, event: &Event) {
    if event.moment == Moment::Continuation {
        return log.step("the prompt event continues a turn; nothing new was typed");
    }
    let places = Places::resolve(hook.env);
    let Ok(session) = state::ensure_session_dir(&places.state_root, &event.session_id) else {
        return log.step("the session's state directory could not be made");
    };
    let marker = session.join(MARKER);
    if said_lately(&marker) {
        return log.step("dedup skip (10 min)");
    }
    let program = std::env::current_exe().unwrap_or_default();
    let config = Config::load(hook.env, &config::file_beside(&program));
    let changed = git::changed_files(&project::hook_dir(hook.env, &event.cwd), &config.exclude);
    if changed.is_empty() {
        return log.step("no significant changes");
    }
    log.step(&format!("significant={}", changed.len()));
    let Some(answer) = hook.render(&event.name, &Reply::text(REMINDER)) else {
        return log.step(&format!("no channel to the model on {}", event.name));
    };
    let _ = fs::File::create(&marker);
    log.output(REMINDER, None);
    let _ = io::stdout().write_all(answer.as_bytes());
}

/// `find MARKER -mmin -10`: the marker was written less than ten minutes ago.
fn said_lately(marker: &Path) -> bool {
    let written = fs::metadata(marker).and_then(|meta| meta.modified());
    written.is_ok_and(|at| {
        SystemTime::now()
            .duration_since(at)
            .is_ok_and(|age| age < QUIET_FOR)
    })
}
