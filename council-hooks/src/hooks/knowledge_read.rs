//! `knowledge-read` (after `get_knowledge` or `brief_me_on`; the agent waits for it): what the tool
//! handed the reader WHOLE is what the reader holds (KC-0.4). It goes into the calling agent's window
//! exactly as a hook's delivery does (`ledger::commit_knowledge`), and the next file context sends it
//! as `held`, so graph-service does not send that body again. `knowledge-read.sh` with
//! `knowledge_read.py` (16a1ad7c) ported.
//!
//! Injected although it prints nothing: the next call's context hook reads what this writes, and a
//! detached write could land after it — the body would then be sent again for nothing.
//!
//! Keyed by the AGENT that called the tool: a subagent shares its parent's session, and its reads are
//! its own.
//!
//! What it does not do: see `crate::tool_answer` — windows and drafts are not whole reads, an omitted
//! entry is not held; see a read made outside the agent's hooks (another client, a probe with curl).

use std::time::{SystemTime, UNIX_EPOCH};

use crate::delivery_key::delivery_key;
use crate::event::{Event, Inbound};
use crate::hook::{read_stdin, Hook};
use crate::log::HookLog;
use crate::places::Places;
use crate::{council_tools, ledger, tool_answer, window};

const NAME: &str = "knowledge-read";

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => record(hook, &log, &event),
        Inbound::Empty => log.step("no payload — nothing to record"),
    }
    log.end(0);
    0
}

fn record(hook: &Hook, log: &HookLog, event: &Event) {
    if event.session_id.is_empty() {
        return log.step("no session_id — nothing to record");
    }
    let root = Places::resolve(hook.env).state_root;
    let agent = &event.reader.agent_id;
    let transcript = window::agent_transcript(&event.reader.transcript, agent);
    let own = window::Transcript {
        path: &transcript,
        mark: hook.compaction(),
    };
    let Some(window) = window::window_dir(&root, &event.session_id, agent, own) else {
        return log.step("no window for this reader — nothing to record");
    };
    let lines = event.tool.as_ref().map_or_else(String::new, |tool| {
        let bare = council_tools::bare(&tool.name).unwrap_or_default();
        tool_answer::whole_reads(bare, &tool_answer::text_of(&tool.result))
            .iter()
            .map(|(fqn, version)| format!("{fqn} {}\n", delivery_key(fqn, version)))
            .collect()
    });
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs() as i64);
    ledger::commit_knowledge(&lines, &window, now);
    log.step(&format!(
        "recorded {} entry(ies) handed over whole",
        lines.lines().count()
    ));
}
