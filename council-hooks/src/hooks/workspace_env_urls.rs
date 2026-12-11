//! `workspace-env-urls` (after a tool, injected): after a shell call that brought a stack up — a
//! `docker compose … up`, `docker-compose … up` or `workspace-env up`, by the expression
//! `workspace-env-urls.sh` used — the app's URLs from `workspace-env urls`, beside the call for the
//! model, so a worker in a task's container (Model B) learns where the stack came up even when it ran
//! compose past the shim.
//!
//! The `workspace-env` shim on PATH is what says "inside a Model B container": without it the hook
//! leaves before its log is opened, which is every machine outside a task. The shim is asked for
//! 15 s at most, inside the 20 s the registration allows.
//!
//! What it does not do: tell a bring-up that failed from one that worked, or an `up` that is only
//! mentioned (`echo docker compose up`) from one that ran — it matches the command's text, and the
//! worst case is URLs said once too often.

use std::io::{self, Write};
use std::process::{Command, Stdio};
use std::sync::OnceLock;
use std::time::Duration;

use regex_lite::Regex;

use crate::agents_here::on_path;
use crate::child;
use crate::event::{Event, Inbound, Moment, Reply, ToolKind};
use crate::hook::{read_stdin, Hook};
use crate::log::HookLog;

const NAME: &str = "workspace-env-urls";
const SHIM: &str = "workspace-env";
pub(crate) const ALLOWANCE: Duration = Duration::from_secs(15);
const BRING_UP: &str = r"(?i)docker(-| )compose\s.*\bup\b|workspace-env\s+up";
const LEAD: &str = "Workspace app is up — open these URLs (point your browser/Playwright here):";

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let Some(shim) = on_path(SHIM, hook.env, std::env::consts::OS) else {
        return 0;
    };
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => {
            log.input(&payload);
            if let Some(command) = brought_up(&event) {
                say_urls(hook, &log, &event, &shim, command);
            } else {
                log.step("not a stack bring-up");
            }
        }
        Inbound::Empty => log.step("no payload — no command to judge"),
    }
    log.end(0);
    0
}

/// The shell command of a call after the tool, when it brought a stack up.
fn brought_up(event: &Event) -> Option<&str> {
    if event.moment != Moment::AfterTool {
        return None;
    }
    let Some(ToolKind::Shell { command }) = event.tool.as_ref().map(|call| &call.kind) else {
        return None;
    };
    static PATTERN: OnceLock<Regex> = OnceLock::new();
    let pattern = PATTERN.get_or_init(|| Regex::new(BRING_UP).expect("a valid expression"));
    pattern.is_match(command).then_some(command.as_str())
}

fn say_urls(hook: &Hook, log: &HookLog, event: &Event, shim: &std::path::Path, command: &str) {
    log.step(&format!("stack bring-up ({} chars)", command.len()));
    let mut ask = Command::new(shim);
    ask.arg("urls").stdin(Stdio::null()).stderr(Stdio::null());
    let urls = match child::output_within(&mut ask, ALLOWANCE) {
        Some((0, urls)) if !urls.trim().is_empty() => urls,
        Some((0, _)) => return log.step("workspace-env urls named no URL"),
        Some((code, _)) => return log.step(&format!("workspace-env urls exited {code}")),
        None => return log.step("workspace-env urls gave no answer within 15 s"),
    };
    let text = format!("{LEAD}\n{}\n", urls.trim_end_matches('\n'));
    let Some(answer) = hook.render(&event.name, &Reply::text(text.clone())) else {
        return log.step(&format!("no channel to the model on {}", event.name));
    };
    log.output(&text, None);
    let _ = io::stdout().write_all(answer.as_bytes());
}
