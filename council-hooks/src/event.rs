//! What every agent's hooks have in common: the moments a hook runs at, the tool call it runs
//! around, and what a hook answers. Reading an agent's payload and writing its answer belong to
//! that agent's adapter (`crate::adapters`); a hook works on this model only (HK invariant 10).
//!
//! What it does not do: say which of these an agent can carry — each adapter renders what its agent
//! acts on and answers "no channel" for the rest (HK invariant 11).

use serde_json::Value;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Moment {
    SessionStart,
    /// The person submitted a prompt.
    Prompt,
    /// The agent runs its prompt event again before a model request that continues a turn
    /// (Qwen Code does, with an empty prompt); nothing new was typed.
    Continuation,
    BeforeTool,
    AfterTool,
    TurnEnd,
    SessionEnd,
    /// An event this program has no common name for; the agent's own name is in `Event::name`.
    Other,
}

/// What a tool call does, whatever the agent calls the tool. Paths are absolute: a relative one is
/// read from the session's directory.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ToolKind {
    Shell {
        command: String,
    },
    Writes {
        paths: Vec<String>,
    },
    Reads {
        path: String,
    },
    /// A tool no recorded payload of this agent has shown; its name is in `ToolCall::name`.
    Other,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ToolCall {
    /// The agent's own name for the tool.
    pub name: String,
    pub kind: ToolKind,
    /// What the tool answered, as text, on an event after the tool; "" where the agent's payload
    /// carries no answer or its adapter does not read it yet.
    pub result: String,
    /// The call's arguments as the agent handed them — an MCP tool's own arguments
    /// (`cited_files`, …); `Value::Null` where its adapter does not read them.
    pub input: Value,
}

impl ToolCall {
    /// A call whose answer and arguments the adapter does not read: `result` is "", `input` null.
    pub fn without_result(name: String, kind: ToolKind) -> Self {
        Self {
            name,
            kind,
            result: String::new(),
            input: Value::Null,
        }
    }
}

#[derive(Debug, Clone)]
pub struct Event {
    pub moment: Moment,
    /// The event as the agent names it, for the log and for the answer's format.
    pub name: String,
    /// The one identity per-session state is keyed by, whatever the agent calls the field.
    pub session_id: String,
    /// The turn this event belongs to, whatever the agent calls the field; "" when it sends none.
    pub turn_id: String,
    pub permission_mode: String,
    /// The end of a turn comes straight after a hook held the previous one (Claude Code's
    /// `stop_hook_active`); false on every other event and where the agent says nothing of it.
    pub held_before: bool,
    pub tool: Option<ToolCall>,
    /// The session's working directory as the agent reports it; "" when the payload names none
    /// that is the session's (Hermes hands over the directory it is installed in).
    pub cwd: String,
    /// What the person typed, on a prompt event, as the agent hands it; None where its adapter does
    /// not read it (Antigravity's payload carries none) or the event is no prompt.
    pub prompt: Option<String>,
    /// Who reads what a hook says on this event, and on which call.
    pub reader: Reader,
    pub payload: Value,
}

/// The reader of an event: a subagent shares its parent's session, so per-reader state is keyed one
/// level down, and one call is told apart from another by its own id.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Reader {
    /// The tool call's own id; "" where the agent sends none.
    pub call_id: String,
    /// The subagent the event comes from; "" for the main agent and where the agent names none.
    pub agent_id: String,
    /// The transcript the agent keeps for this session; "" where it names none.
    pub transcript: String,
    /// The kind of subagent the event comes from (its definition's name); "" where none is named.
    pub agent_type: String,
}

/// Text for the model, optionally one line the person sees on screen, before a call a refusal of
/// that call with the reason the model reads, and at the end of a turn a hold of that end with the
/// reason the model goes on from. An agent's dialect says which of these it can carry; one it
/// cannot is not printed.
#[derive(Debug, Clone, Default)]
pub struct Reply {
    pub context: String,
    pub said: Option<String>,
    pub refusal: Option<String>,
    pub hold: Option<String>,
}

impl Reply {
    /// Text for the model and nothing else.
    pub fn text(context: impl Into<String>) -> Self {
        Self {
            context: context.into(),
            ..Self::default()
        }
    }

    /// The end of the turn held, with the reason the model reads and goes on from.
    pub fn hold(reason: impl Into<String>) -> Self {
        Self {
            hold: Some(reason.into()),
            ..Self::default()
        }
    }

    /// The line the person sees, and nothing for the model.
    pub fn said_only(said: impl Into<String>) -> Self {
        Self {
            said: Some(said.into()),
            ..Self::default()
        }
    }

    /// Text for the model, and the line the person sees.
    pub fn said(context: impl Into<String>, said: impl Into<String>) -> Self {
        Self {
            context: context.into(),
            said: Some(said.into()),
            ..Self::default()
        }
    }
}

// One value per run of a hook, so the size of its largest variant costs nothing worth a box.
#[allow(clippy::large_enum_variant)]
#[derive(Debug)]
pub enum Inbound {
    Event(Event),
    /// Another agent's payload under this registration: Cursor and Grok Build run Claude Code's
    /// hooks (HK-0.4), and a hook steps aside; an agent's own hooks come with its adapter.
    StepAside(ForeignCaller),
    /// Nothing on stdin: a hook started by hand.
    Empty,
}

#[derive(Debug, PartialEq, Eq)]
pub struct ForeignCaller {
    pub agent: &'static str,
    pub markers: String,
    pub event: String,
}

impl ForeignCaller {
    /// The one line a hook leaves when it steps aside, naming the agent its registration speaks
    /// for. Under Claude Code's registration it is `hook_read_payload`'s line word for word, so a
    /// reader of the log counts the program's yields with the bash hooks'.
    pub fn step_aside_line(&self, host: &str) -> String {
        let event = if self.event.is_empty() {
            "?"
        } else {
            &self.event
        };
        format!(
            "step aside: called by {agent}, not by {host} (event={event} markers={markers}) — \
             these hooks act for {host} only; an agent's own Council hooks come with its adapter (HK-6)",
            agent = self.agent,
            markers = self.markers,
        )
    }
}
