//! The `pi` dialect, spoken by pi and oh-my-pi: the payload Council's extension
//! (`scripts/hooks/ai-council-conventions/pi_extension/ai-council.js`) builds inside the agent, and the
//! handler answer the extension hands back. Measured on pi 1.6.0 and oh-my-pi 19.1.0 in a sandbox, on a
//! fake model (HK-6.6, `tests/payloads/pi/`, `tests/payloads/oh-my-pi/`):
//!
//! - the extension sends `hook_event_name` (the agent's event), `session_id` (from its session
//!   manager), `cwd` (`ctx.cwd`, the session's directory) and `event` — the event's own fields under
//!   the agent's names (`toolName`, `input`, `reason`, …);
//! - both agents name their tools `bash`, `write`, `edit` and `read`; oh-my-pi fills `path` and
//!   `paths` into its `edit` input itself;
//! - a turn ends with `agent_before_settle` in pi and `session_stop` in oh-my-pi;
//! - the message `before_agent_start` returns reaches the model, once a turn, in both; a tool result's
//!   `additionalContext` reaches it in oh-my-pi only, so text goes on the prompt event alone.
//!
//! What it does not do: read a turn id — neither agent hands one to every event. Nor tell oh-my-pi's
//! `before_agent_start` with `reason: "revive"` (a parked subagent revived, its answer discarded) from
//! a prompt: no such payload was recorded. Nor render a refusal or a held turn: both agents act on
//! `{block, reason}` on `tool_call`, and those arrive with the first hook that needs them (HK-3).

use serde_json::{json, Value};

use super::{absolute, text_at};
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::{Gap, Lack};
use crate::hook::Dialect;
use crate::json::{answer_text, field};
use crate::process::ClientProcess;

/// The dialect, with the client process of the agent speaking it.
pub struct Pi {
    client: ClientProcess,
}

/// pi's process is `pi`, oh-my-pi's `omp`: each runs Council's extension in its own process, which starts
/// the hook program directly. oh-my-pi starts its MCP servers from a worker daemon of its own (`omp
/// __omp_worker_daemon`), which the bridge reads past (`process::kin`). Measured on pi 1.6.0 and oh-my-pi
/// 19.1.0, HK-7.43.
const PI_CLIENT: ClientProcess = ClientProcess {
    names: &["pi"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};
const OH_MY_PI_CLIENT: ClientProcess = ClientProcess {
    names: &["omp"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

impl Pi {
    /// The dialect as `agent` (pi or oh-my-pi) speaks it.
    pub fn for_agent(agent: &str) -> Self {
        let client = if agent == "oh-my-pi" {
            OH_MY_PI_CLIENT
        } else {
            PI_CLIENT
        };
        Self { client }
    }
}

impl Dialect for Pi {
    fn client(&self) -> Option<ClientProcess> {
        Some(self.client)
    }

    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let name = field(&payload, "hook_event_name");
        Inbound::Event(Event {
            moment: moment_of(&name),
            session_id: field(&payload, "session_id"),
            turn_id: String::new(),
            permission_mode: String::new(),
            held_before: false,
            tool: tool_of(&payload),
            cwd: field(&payload, "cwd"),
            prompt: text_at(&payload, &["event", "prompt"]),
            reader: Reader::default(),
            name,
            payload,
        })
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        if event_name != "before_agent_start" {
            return None;
        }
        if reply.context.is_empty() {
            return Some(String::new());
        }
        let message =
            json!({"customType": "ai-council", "content": reply.context, "display": false});
        Some(format!("{}\n", json!({ "message": message })))
    }
}

fn moment_of(name: &str) -> Moment {
    match name {
        "session_start" => Moment::SessionStart,
        "before_agent_start" => Moment::Prompt,
        "tool_call" => Moment::BeforeTool,
        "tool_result" => Moment::AfterTool,
        "agent_before_settle" | "session_stop" => Moment::TurnEnd,
        "session_shutdown" => Moment::SessionEnd,
        _ => Moment::Other,
    }
}

fn tool_of(payload: &Value) -> Option<ToolCall> {
    let event = &payload["event"];
    let name = field(event, "toolName");
    if name.is_empty() {
        return None;
    }
    let (cwd, input) = (field(payload, "cwd"), &event["input"]);
    let kind = match name.as_str() {
        "bash" => ToolKind::Shell {
            command: field(input, "command"),
        },
        "write" | "edit" => writes(&cwd, input),
        "read" => ToolKind::Reads {
            path: absolute(&cwd, &field(input, "path")),
        },
        _ => ToolKind::Other,
    };
    let result = answer_text(&event["content"]);
    Some(ToolCall {
        name,
        kind,
        result,
        input: input.clone(),
    })
}

/// The files a `write` or `edit` names: oh-my-pi's `paths` when it gives them, else `path`.
fn writes(cwd: &str, input: &Value) -> ToolKind {
    let mut paths: Vec<String> = input["paths"]
        .as_array()
        .map(|all| {
            all.iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();
    if paths.is_empty() {
        paths.push(field(input, "path"));
    }
    paths.retain(|path| !path.is_empty());
    if paths.is_empty() {
        return ToolKind::Other;
    }
    ToolKind::Writes {
        paths: paths.iter().map(|path| absolute(cwd, path)).collect(),
    }
}

type Lacks = &'static [Lack];

/// The hooks of the program `agent` cannot run, and why (HK invariant 11): oh-my-pi gives the model
/// MCP tools as shell commands, so a write reaches the hook as `bash`.
pub fn lacks(agent: &str) -> Lacks {
    match agent {
        "pi" => PI_LACKS,
        "oh-my-pi" => OH_MY_PI_LACKS,
        _ => &[],
    }
}

const PI_LACKS: Lacks = &[("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),("install-status", Gap::Agent, "no channel from a hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("project-conventions", Gap::Council, "whether this agent keeps the message a before_agent_start hook adds in the history for the later turns of a session is not measured yet, and a rule handed over is not handed again in the window, so no rules are registered on the prompt"),
    ("completion-check", Gap::Council, "whether this agent's end-of-turn event (agent_before_settle / session_stop) can hold the turn with a reason the model reads is not measured yet, so the checklist is not handed over"),
    (
        "context", Gap::Agent,
        "only the message before_agent_start returns reaches the model, once a turn (measured on pi 1.6.0), so a file's context cannot arrive with the call that touches it",
    ),
    (
        "recall-trigger", Gap::Agent,
        "a recollection is said beside the call that acts, the channel a file's context needs: only the message before_agent_start returns reaches the model, once a turn (measured on pi 1.6.0), so a file's context cannot arrive with the call that touches it",
    ),
    (
        "kb-gate", Gap::Council,
        "the gate judges by the agent's own files — its transcript of knowledge calls, where it registers Council's MCP server, how the person waives the gate, its subagents' definitions — and for pi those readers are not built, so the KB-first gate is not registered",
    ),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("knowledge-read", Gap::Agent, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    (
        "deliver-to-agent", Gap::Agent,
        "only the message before_agent_start returns reaches the model, once a turn (measured on pi 1.6.0), so a refusal before a call cannot hand material over",
    ),
];

const OH_MY_PI_LACKS: Lacks = &[("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),("install-status", Gap::Agent, "no channel from a hook to the person in the session is measured for this agent; the same problems reach the person in Council, Profile → My computers"),("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("project-conventions", Gap::Council, "whether this agent keeps the message a before_agent_start hook adds in the history for the later turns of a session is not measured yet, and a rule handed over is not handed again in the window, so no rules are registered on the prompt"),
    ("completion-check", Gap::Council, "whether this agent's end-of-turn event (agent_before_settle / session_stop) can hold the turn with a reason the model reads is not measured yet, so the checklist is not handed over"),
    (
        "context", Gap::Agent,
        "only the message before_agent_start returns reaches the model, once a turn (measured on 19.1.0), so a file's context cannot arrive with the call that touches it",
    ),
    (
        "recall-trigger", Gap::Agent,
        "a recollection is said beside the call that acts, the channel a file's context needs: only the message before_agent_start returns reaches the model, once a turn (measured on 19.1.0), so a file's context cannot arrive with the call that touches it",
    ),
    (
        "kb-gate", Gap::Council,
        "the gate judges by the agent's own files — its transcript of knowledge calls, where it registers Council's MCP server, how the person waives the gate, its subagents' definitions — and for oh-my-pi those readers are not built, so the KB-first gate is not registered",
    ),
    ("kb-marker", Gap::Council, "it opens the KB-first gate, and the gate is not registered for this agent (kb-gate), so there is nothing for it to open"),
    ("knowledge-read", Gap::Agent, "it records what a knowledge read handed over whole, for the file context to send as held, and the file context is not registered for this agent (context), so nothing would read the record"),
    (
        "deliver-to-agent", Gap::Agent,
        "only the message before_agent_start returns reaches the model, once a turn (measured on 19.1.0), so a refusal before a call cannot hand material over",
    ),
    (
        "knowledge-tree", Gap::Agent,
        "oh-my-pi runs MCP tools as shell commands, so a hook cannot tell a knowledge write from any other command (measured on 19.1.0)",
    ),
    (
        "session-link", Gap::Agent,
        "oh-my-pi runs MCP tools as shell commands, so a hook cannot tell which Council tool a command called (measured on 19.1.0)",
    ),
    (
        "knowledge-provenance", Gap::Agent,
        "oh-my-pi runs MCP tools as shell commands, so a hook cannot tell a knowledge write from any other command (measured on 19.1.0)",
    ),
];
