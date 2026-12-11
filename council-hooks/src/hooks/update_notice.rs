//! `update-notice` (prompt event, injected — on Grok Build a tool event, whose prompt event carries
//! no text to the model): print once what the last hooks update replaced, then remove the notice.
//! Where the agent's adapter says the event has no channel to the model, the notice stays.
//!
//! The installer (download mode) writes `.ai-council-update-notice` in the hooks root when it had
//! to replace hook files the person edited by hand; the next prompt of whichever session — of
//! whichever agent — comes first hands the text over. The question the file answers is "has the
//! PERSON been told": one person, one machine, one hooks root for every agent, so it is not
//! per-session state.
//!
//! The common path is one file test and an exit, before the log is opened: no notice, no line.
//!
//! What it does not do: pass a notice that is not UTF-8 through as bytes — it reaches the person
//! and the log as lossy text (U+FFFD), where `update-notice.sh` passed the bytes on; and keep NUL
//! bytes, which bash's command substitution dropped too (`$(cat …)`).

use std::fs;
use std::io::{self, Write};
use std::path::Path;

use crate::event::{Inbound, Reply};
use crate::hook::{read_stdin, Hook};
use crate::log::HookLog;
use crate::places::Places;

const NAME: &str = "update-notice";
const NOTICE: &str = ".ai-council-update-notice";

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let notice = Places::resolve(hook.env).hooks_root.join(NOTICE);
    if !notice.is_file() {
        return 0;
    }
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    let event = match hook.read(&payload) {
        Inbound::StepAside(caller) => {
            log.step(&hook.step_aside_line(&caller));
            log.end(0);
            return 0;
        }
        Inbound::Event(event) => event.name,
        Inbound::Empty => String::new(),
    };
    log.input(&payload);
    hand_over(hook, &log, &notice, &event);
    log.end(0);
    0
}

/// Print the notice and remove it — or, where `event` has no channel to the agent's model, keep it.
fn hand_over(hook: &Hook, log: &HookLog, notice: &Path, event: &str) {
    let reply = Reply::text(message(fs::read(notice).unwrap_or_default()));
    let Some(answer) = hook.render(event, &reply) else {
        log.step(&format!(
            "no channel to the model on {event}; the notice is kept for an event that has one"
        ));
        return;
    };
    let _ = fs::remove_file(notice);
    if !reply.context.is_empty() {
        log.output(&reply.context, None);
        let _ = io::stdout().write_all(answer.as_bytes());
    }
}

/// What `$(cat notice)` yields: NUL bytes dropped, every trailing newline stripped.
fn message(mut bytes: Vec<u8>) -> String {
    bytes.retain(|&byte| byte != 0);
    let text = String::from_utf8_lossy(&bytes).into_owned();
    text.trim_end_matches('\n').to_owned()
}

#[cfg(test)]
mod tests {
    use super::message;

    #[test]
    fn the_text_is_what_command_substitution_leaves() {
        assert_eq!(message(b"a\nb\n\n".to_vec()), "a\nb");
        assert_eq!(message(b"\n\n".to_vec()), "");
        assert_eq!(message(b"x\0y\r\n".to_vec()), "xy\r");
    }
}
