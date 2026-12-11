//! What a hook module is handed: the environment, the agent its registration names, and that
//! agent's dialect behind a trait. A hook reads its payload and writes its answer through this
//! and nothing else, so one hook serves every agent (HK invariant 10; the gate is
//! `tests/no_hook_knows_an_adapter.rs`).

use std::io::{self, IsTerminal, Read};
use std::path::Path;

use crate::channel::Channels;
use crate::env::Env;
use crate::event::{Event, ForeignCaller, Inbound, Moment, Reply};
use crate::gate_reader::GateReader;
use crate::process::ClientProcess;
use crate::transcript::{Form, Mark};

/// One agent's side of the hook contract: its payload and its answer format.
pub trait Dialect {
    fn read(&self, text: &str) -> Inbound;
    /// What the hook prints for `reply` on the agent's event `event_name` ("" when no payload came),
    /// or None when nothing printed on that event reaches the agent's model — a hook then keeps what
    /// it had to say for an event that can carry it.
    fn render(&self, event_name: &str, reply: &Reply) -> Option<String>;
    /// One answer from what several of the program's hooks printed on one event, for an agent that
    /// runs one command per event (`council-hooks hook-file`, Cline). The default puts them one after
    /// another, which is right only for answers that are plain text.
    fn merge(&self, answers: &[String]) -> String {
        answers.concat()
    }
    /// What the agent's channels on a tool call carry, as measured; `None` where nobody measured.
    fn channels(&self) -> Option<Channels> {
        None
    }
    /// What the knowledge-base gate reads in this agent's own files; `None` where they are not
    /// measured, and the gate then has nothing to judge by.
    fn gate(&self) -> Option<&'static GateReader> {
        None
    }
    /// How the agent's client process is recognised among a hook's ancestors; `None` where no
    /// hook of this agent needs to know it.
    fn client(&self) -> Option<ClientProcess> {
        None
    }
    /// How the agent writes its own session record, as recorded; `None` where nobody recorded it,
    /// and a hook that reads the record then has nothing to read it by.
    fn transcript(&self) -> Option<&'static Form> {
        None
    }
    /// Whether a hook that fails — exits with a code other than 0, or panics — refuses the agent's
    /// call: Copilot CLI refuses a call whose PreToolUse hook failed (measured on 1.0.118), so for it
    /// the program exits 0 whatever befalls it (`cli::run_hook`).
    fn failure_refuses(&self) -> bool {
        false
    }
    /// Whether the agent's session ids are unique only within one install (Goose numbers them by
    /// day in the person's own database). Such an id is keyed with the install's mark by `Hook::read`,
    /// so neither the state here nor the server's session rows take two people's sessions for one.
    fn local_sessions(&self) -> bool {
        false
    }
}

/// The agent a registration names (`council-hooks --agent <id>`), as the registry names it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Agent {
    pub id: String,
    pub name: String,
}

pub struct Hook<'a> {
    pub env: &'a Env,
    pub agent: Agent,
    dialect: Box<dyn Dialect>,
}

impl<'a> Hook<'a> {
    pub fn new(env: &'a Env, agent: Agent, dialect: Box<dyn Dialect>) -> Self {
        Self {
            env,
            agent,
            dialect,
        }
    }

    pub fn read(&self, text: &str) -> Inbound {
        let mut inbound = self.dialect.read(text);
        if let Inbound::Event(event) = &mut inbound {
            if self.dialect.local_sessions() && !event.session_id.is_empty() {
                event.session_id = self.keyed(&event.session_id);
            }
            self.find_record(event);
        }
        inbound
    }

    /// The agent's record, where its payload names none (`Form::located`), and — on a call's events —
    /// caught up with that call for an agent that writes it late (`Form::started`).
    fn find_record(&self, event: &mut Event) {
        let Some(form) = self.transcript() else {
            return;
        };
        if event.reader.transcript.is_empty() {
            if let Some(located) = form.located {
                event.reader.transcript = located(self.env, &event.session_id).unwrap_or_default();
            }
        }
        let on_a_call = matches!(event.moment, Moment::BeforeTool | Moment::AfterTool);
        if let (Some(called), Some(tool), true) = (form.called, &event.tool, on_a_call) {
            if event.reader.call_id.is_empty() && !event.reader.transcript.is_empty() {
                let record = Path::new(&event.reader.transcript);
                event.reader.call_id =
                    crate::transcript::call_of(record, called, &tool.name, &tool.input)
                        .unwrap_or_default();
            }
        }
        let (record, call) = (&event.reader.transcript, &event.reader.call_id);
        if let Some(started) = form.started.filter(|_| on_a_call) {
            if !record.is_empty() && !call.is_empty() {
                crate::transcript::settle(
                    Path::new(record),
                    started,
                    call,
                    crate::transcript::SETTLE,
                );
            }
        }
    }

    /// `<agent>-<install mark>-<id>`; the bare id where the install's mark cannot be kept.
    fn keyed(&self, id: &str) -> String {
        let root = crate::places::Places::resolve(self.env).hooks_root;
        crate::report_machine::install_mark(&root).map_or_else(
            || id.to_owned(),
            |mark| format!("{}-{mark}-{id}", self.agent.id),
        )
    }

    pub fn channels(&self) -> Option<Channels> {
        self.dialect.channels()
    }

    pub fn gate(&self) -> Option<&'static GateReader> {
        self.dialect.gate()
    }

    pub fn client(&self) -> Option<ClientProcess> {
        self.dialect.client()
    }

    pub fn transcript(&self) -> Option<&'static Form> {
        self.dialect.transcript()
    }

    /// The line that marks a compaction in this agent's record (`window::window_dir`).
    pub fn compaction(&self) -> Option<Mark> {
        self.transcript().map(|form| form.compaction)
    }

    pub fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        self.dialect.render(event_name, reply)
    }

    pub fn failure_refuses(&self) -> bool {
        self.dialect.failure_refuses()
    }

    pub fn step_aside_line(&self, caller: &ForeignCaller) -> String {
        caller.step_aside_line(&self.agent.name)
    }
}

/// stdin as `hook_read_payload` reads it: a terminal gives nothing.
pub fn read_stdin() -> String {
    let mut text = String::new();
    if !io::stdin().is_terminal() {
        let _ = io::stdin().read_to_string(&mut text);
    }
    text
}

/// The hook's own exit code — except for an agent that refuses a call whose hook failed
/// (`Hook::failure_refuses`): there a failure, a panic included, is said on stderr and the program
/// exits 0, so Council's trouble never stands between the person and their own call.
pub(crate) fn guarded(refuses: bool, name: &str, run: impl FnOnce() -> i32) -> i32 {
    if !refuses {
        return run();
    }
    match std::panic::catch_unwind(std::panic::AssertUnwindSafe(run)) {
        Ok(0) => 0,
        Ok(code) => {
            eprintln!(
                "council-hooks {name}: ended with {code}; exiting 0 so the call is not refused"
            );
            0
        }
        Err(_) => {
            eprintln!("council-hooks {name}: failed; exiting 0 so the call is not refused");
            0
        }
    }
}

#[cfg(test)]
mod tests {
    use super::guarded;

    #[test]
    fn a_failed_hook_exits_0_only_where_a_failure_refuses_the_call() {
        assert_eq!(guarded(true, "h", || panic!("the hook broke")), 0);
        assert_eq!(guarded(true, "h", || 3), 0);
        assert_eq!(guarded(false, "h", || 3), 3);
        let unguarded = std::panic::catch_unwind(|| guarded(false, "h", || panic!("broke")));
        assert!(unguarded.is_err(), "elsewhere a panic stays a panic");
    }
}
