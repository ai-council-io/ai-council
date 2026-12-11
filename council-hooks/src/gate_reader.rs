//! What the knowledge-base gate (`hooks::kb_gate`) reads in an agent's own files, which differ per
//! agent: how its knowledge-base tools are spelled in its transcript, which input of a tool names
//! the file the call is about, where it registers Council's MCP server, how the person waives the
//! gate, and how a subagent's tools are told. A dialect hands one over for an agent whose files are
//! measured (`Dialect::gate`); for any other the gate has nothing to judge by, and the agent's
//! `LACKS` says so (HK invariant 11).

use std::path::Path;

use crate::agent_tools::Subagent;
use crate::env::Env;
use crate::event::ToolCall;

pub struct GateReader {
    /// What a knowledge-base tool's name starts with in this agent's transcript and definitions.
    pub prefix: &'static str,
    /// The file a call that is not a shell command is about, as the agent's input names it.
    pub gated_path: fn(&ToolCall) -> String,
    /// The sentence naming Council's MCP registration, or `None` when there is none.
    pub registration: fn(&Env, &str, &Path) -> Option<String>,
    /// Whether the person waived the gate for the conversation this transcript records.
    pub waived: fn(&Path, &[&str]) -> bool,
    /// Whether a subagent has the knowledge-base tools: `yes`, `no` or `unknown`, and why.
    pub subagent: fn(&Subagent, &str) -> (String, String),
    /// What the refusal tells the model about reaching the tools in this agent.
    pub help: Help,
}

/// The agent's own ways the refusal names: they differ, and a way another agent has is no help.
pub struct Help {
    /// How the agent hands over a tool it keeps out of the upfront list; `None` where it lists them.
    pub deferred: Option<Deferred>,
    /// The person's own command that waives the gate for one conversation; `None` where there is none.
    pub waiver: Option<&'static str>,
    /// The agent reaches Council through the stdio bridge (`council-hooks mcp-bridge`), which starts a
    /// lost session again and retries the call on its own.
    pub bridge: bool,
    /// What the person does to start a fresh connection to Council.
    pub reconnect: &'static str,
}

pub struct Deferred {
    /// The tool that loads a deferred tool.
    pub search: &'static str,
    /// The load and the call after it: `{select}` is every knowledge tool, comma-joined; `{one}` the first.
    pub load: &'static str,
}

/// The agent's own subagents are not recorded: whether one has the tools is not known.
pub fn subagents_not_recorded(_agent: &Subagent, _kb_tools: &str) -> (String, String) {
    (
        "unknown".to_owned(),
        "this agent's subagents are not recorded".to_owned(),
    )
}

/// The agent has no command by which the person waives the gate.
pub fn never_waived(_transcript: &Path, _kb_tools: &[&str]) -> bool {
    false
}

/// The gate reader of the agent the registry names `id` — for a test inside `src/hooks/`, which may
/// not name an adapter (`tests/no_hook_knows_an_adapter.rs`).
#[cfg(test)]
pub(crate) fn of_agent(id: &str) -> Option<&'static GateReader> {
    crate::adapters::for_agent(id).ok()?.1.gate()
}
