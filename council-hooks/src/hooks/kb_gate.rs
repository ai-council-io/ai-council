//! ENFORCES: knowledge-base-first-never-read-code-before-reading-the-kb
//!
//! `kb-gate` (before a tool that reads or edits the project; the agent waits for it): a call that
//! reads or edits the project's CODE is refused until the agent has consulted the knowledge base
//! about that part of the project in its current context window. `kb-gate.sh` (16a1ad7c) ported
//! check for check (HK-3.2), cheap and permissive checks first:
//!
//! 1. the gate is switched on (`AI_COUNCIL_KB_GATE_ENABLED`, else `kb_gate_enabled`);
//! 2. a shell command reads the project (`crate::bash_reads`), and what it reads is code — inside
//!    the project and not excluded; a file tool's path likewise, and plan work is never refused;
//! 3. the project is a Council project;
//! 4. the place — its TERRITORY (`services/<name>`, `packages/<name>`, else the first folder) — is
//!    open: the marker of this window, or the agent's own transcript asking the base about it;
//! 5. the person waived the gate for this session (`/council-without-kb`);
//! 6. a subagent with no knowledge-base tools is let through, told once per window why;
//! 7. what the context hook beside this one delivered about the place on this call opens it;
//! 8. the window has exhausted a refusal budget (`kb_gate_max_denials`) — fail open;
//! 9. Council's MCP server is registered in the client at all;
//!
//! else the call is refused, the refusal owed until the agent's transcript shows it arrived.
//! `super::kb_gate_place`, `super::kb_gate_open` and `super::kb_gate_refuse` hold the steps.
//!
//! What it does not do: open on a question the agent asked about another place; judge
//! `python3 -c "print(open(…).read())"` — a guardrail, not a sandbox; see a dead MCP server (the
//! budget is for that); work for an agent whose files it cannot read (`Hook::gate` is `None`,
//! and the agent's `LACKS` says so). The project directory is `CLAUDE_PROJECT_DIR`, else the
//! session's directory from the payload, as every hook of this program takes it — the bash hook
//! read `$PWD` there.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use super::kb_gate_place::{self, Place};
use super::{kb_gate_open, kb_gate_refuse};
use crate::budget::Budget;
use crate::config::{self, Config};
use crate::event::{Event, Inbound, Reply, ToolCall};
use crate::gate_reader::GateReader;
use crate::hook::{read_stdin, Hook};
use crate::log::HookLog;
use crate::places::Places;
use crate::project::{self, Project};
use crate::transcript::Form;
use crate::window;

const NAME: &str = "kb-gate";
/// `hook_budget 9`, inside the 10 s the registration gives it.
pub(crate) const BUDGET: Duration = Duration::from_secs(9);
/// The refusal's opening sentence, by which its witness finds it in the transcript.
pub const PHRASE: &str = "BLOCKED by the AI Council KB-first gate";
/// The knowledge-base tools whose call counts as consulting the base, bare.
pub(super) const KB_TOOLS: [&str; 5] = [
    "list_knowledge",
    "get_knowledge",
    "brief_me_on",
    "list_conventions",
    "ask_question",
];

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => {
            log.input(&payload);
            answer(hook, &log, &event);
        }
        Inbound::Empty => log.step("no payload"),
    }
    log.end(0);
    0
}

/// One call, as far as it has been read.
pub(super) struct Call<'a> {
    pub(super) hook: &'a Hook<'a>,
    pub(super) log: &'a HookLog,
    pub(super) event: &'a Event,
    pub(super) tool: &'a ToolCall,
    pub(super) gate: &'static GateReader,
    /// How the agent writes the record the gate reads.
    pub(super) form: &'static Form,
    pub(super) config: Config,
    pub(super) budget: Budget,
    pub(super) root: PathBuf,
    /// The project's directory, `PROJECT_DIR` of the bash hook.
    pub(super) project_dir: String,
}

fn answer(hook: &Hook, log: &HookLog, event: &Event) {
    let (Some(gate), Some(form)) = (hook.gate(), hook.transcript()) else {
        return log.step("this agent's files are not known to the gate — fail-open");
    };
    let config = Config::load(hook.env, &config::file_beside(&program()));
    if !enabled(hook, log, &config) {
        return;
    }
    // `KB_STATE_DIR="$(hook_agent_dir …)"`: the bash gate made the agent's directory here, before any
    // check, so a call it let through left it too.
    let _ = window::agent_dir(
        &Places::resolve(hook.env).state_root,
        &event.session_id,
        &event.reader.agent_id,
    );
    let Some(tool) = event.tool.as_ref() else {
        return log.step("payload carries no tool_name — fail-open");
    };
    let session = or(&event.session_id, "none");
    log.step(&format!("tool={} session={session}", tool.name));
    judge(&Call {
        hook,
        log,
        event,
        tool,
        gate,
        form,
        config,
        budget: Budget::from_start(Instant::now(), BUDGET, hook.env),
        root: Places::resolve(hook.env).state_root,
        project_dir: project_dir(hook, event),
    });
}

/// `AI_COUNCIL_KB_GATE_ENABLED`, else `kb_gate_enabled`: anything but `true` lets every call through.
fn enabled(hook: &Hook, log: &HookLog, config: &Config) -> bool {
    let enabled = env_or(hook, "AI_COUNCIL_KB_GATE_ENABLED", || {
        config.value("kb_gate_enabled", "true")
    });
    if enabled != "true" {
        log.step(&format!(
            "gate disabled (AI_COUNCIL_KB_GATE_ENABLED={enabled})"
        ));
    }
    enabled == "true"
}

/// `${TEXT:-FALLBACK}`.
pub(super) fn or<'a>(text: &'a str, fallback: &'a str) -> &'a str {
    if text.is_empty() {
        fallback
    } else {
        text
    }
}

fn project_dir(hook: &Hook, event: &Event) -> String {
    let dir = project::hook_dir(hook.env, &event.cwd);
    dir.to_string_lossy().into_owned()
}

/// Steps 2 to 9, in order; each that lets the call through ends here.
fn judge(call: &Call) {
    let Some(touched) = kb_gate_place::touched(call) else {
        return;
    };
    let event = call.event;
    if event.session_id.is_empty() && event.reader.transcript.is_empty() {
        return call.log.step("no session_id and no transcript — fail-open");
    }
    let Some(project) = resolved(call) else {
        return call.log.step("no project_id — fail-open");
    };
    let Some(place) = kb_gate_place::place(call, &project, &touched) else {
        return;
    };
    if let kb_gate_open::Gate::Shut(delivery) = kb_gate_open::opens(call, &project, &place) {
        kb_gate_refuse::refuse(call, &project, &place, &delivery);
    }
}

fn resolved(call: &Call) -> Option<Project> {
    let places = Places::resolve(call.hook.env);
    let http = crate::http::Http::new(&call.config);
    let ask = project::Ask {
        env: call.hook.env,
        config: &call.config,
        state_root: &places.state_root,
        http: &http,
        budget: &call.budget,
        log: call.log,
    };
    project::resolve(&ask, Path::new(&call.project_dir))
}

fn program() -> PathBuf {
    std::env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"))
}

/// The variable, else what `config` reads — `${VAR:-$(hook_config_value …)}`.
fn env_or(hook: &Hook, variable: &str, config: impl FnOnce() -> String) -> String {
    hook.env.get(variable).map_or_else(config, str::to_owned)
}

/// The window of the agent whose transcript the gate read.
pub(super) fn current_window(call: &Call, place: &Place) -> Option<PathBuf> {
    let (session, agent) = (&call.event.session_id, &call.event.reader.agent_id);
    let own = window::Transcript {
        path: &place.transcript,
        mark: Some(call.form.compaction),
    };
    window::window_dir(&call.root, session, agent, own)
}

/// The refusal of this call, with its reason.
pub(super) fn refuse_with(call: &Call, reason: String) {
    let beside = beside_the_call(call, &reason);
    print(
        call,
        &Reply {
            refusal: Some(reason),
            context: beside,
            ..Reply::default()
        },
    );
}

/// The refusal's own words again in `additionalContext`, for an agent whose channel beside a call is
/// narrow: measured on Codex 0.177.1, a deny inside an `exec` cell loses its reason while
/// `additionalContext` from the same answer arrives (`knowledge/note/2e07764e…`).
fn beside_the_call(call: &Call, reason: &str) -> String {
    match call.hook.channels() {
        Some(channels) if channels.wide.is_none() => reason.to_owned(),
        _ => String::new(),
    }
}

/// The answer in the agent's own format. The gate is registered before a tool call only, so a
/// payload that names no event is answered as that one, as the bash hook answered every payload.
pub(super) fn print(call: &Call, reply: &Reply) {
    let event = or(&call.event.name, "PreToolUse");
    let Some(answer) = call.hook.render(event, reply) else {
        return;
    };
    call.log.output(&reply.context, reply.said.as_deref());
    let _ = std::io::stdout().write_all(answer.as_bytes());
}
