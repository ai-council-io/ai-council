//! What Council does for a person, named the way the person knows it, and how much of it works in
//! one agent. A hook is a mechanism; a person thinks in functions — "the project's rules reach the
//! agent", not `project-conventions`. Every hook row of `cli::SUBCOMMANDS` says what it serves, so
//! a hook nobody placed does not build, and the words for each function live here and nowhere else:
//! the install's summary prints them, and Council's screens show what the computer reported.
//!
//! What it does not do: judge a function live. A function "works" in an agent when every hook that
//! serves it is registered there whole — the adapter's own declaration (`adapters::lacks`), not a
//! run. An adapter built without a recording of its agent is said as such (`State::Unchecked`).

use crate::cli::SUBCOMMANDS;

/// Why a hook does not run in an agent, as the person can act on it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Gap {
    /// The agent has no way for it — a property of the agent.
    Agent,
    /// Council has not established it, or not built it, for this agent yet — Council's to do.
    Council,
}

impl Gap {
    pub fn label(self) -> &'static str {
        match self {
            Gap::Agent => "agent",
            Gap::Council => "council",
        }
    }
}

/// One entry of an adapter's `LACKS`: a hook (`<hook>`) or a part of one (`<hook>:<part>`), the
/// kind of gap, and why — the technical reason, said under the person's words.
pub type Lack = (&'static str, Gap, &'static str);

/// What Council does for the person, in the agent's session.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Function {
    Rules,
    FileKnowledge,
    KnowledgeFirst,
    Checklist,
    DocReminder,
    Reanalysis,
    Activity,
    Updates,
}

pub const ALL: [Function; 8] = [
    Function::Rules,
    Function::FileKnowledge,
    Function::KnowledgeFirst,
    Function::Checklist,
    Function::DocReminder,
    Function::Reanalysis,
    Function::Activity,
    Function::Updates,
];

impl Function {
    pub fn id(self) -> &'static str {
        match self {
            Function::Rules => "rules",
            Function::FileKnowledge => "file-knowledge",
            Function::KnowledgeFirst => "knowledge-first",
            Function::Checklist => "checklist",
            Function::DocReminder => "doc-reminder",
            Function::Reanalysis => "reanalysis",
            Function::Activity => "activity",
            Function::Updates => "updates",
        }
    }

    /// The function's name on the person's screen.
    pub fn name(self) -> &'static str {
        match self {
            Function::Rules => "Project rules",
            Function::FileKnowledge => "Knowledge about files",
            Function::KnowledgeFirst => "Knowledge base first",
            Function::Checklist => "End-of-turn checklist",
            Function::DocReminder => "Documentation reminder",
            Function::Reanalysis => "Re-analysis of changes",
            Function::Activity => "Session activity in Council",
            Function::Updates => "Automatic updates",
        }
    }

    /// What it does, in one sentence.
    pub fn what(self) -> &'static str {
        match self {
            Function::Rules => "The project's rules reach the agent with each request.",
            Function::FileKnowledge => "What the knowledge base holds about a file reaches the agent when it opens or edits that file.",
            Function::KnowledgeFirst => "The agent asks the knowledge base before it reads the project's code.",
            Function::Checklist => "Before the agent ends its turn, it is reminded of the rules for the files it changed.",
            Function::DocReminder => "The agent is reminded of documentation its changes may have made stale.",
            Function::Reanalysis => "Council re-analyses the files the agent changed, so the project's picture stays current.",
            Function::Activity => "Council records what the session did, for MCP Live and beside the knowledge it wrote.",
            Function::Updates => "Council's hooks update themselves when a session starts.",
        }
    }

    /// The hooks of the program that serve it, read off the table that dispatches them.
    pub fn hooks(self) -> Vec<&'static str> {
        SUBCOMMANDS
            .iter()
            .filter(|subcommand| subcommand.serves() == Some(Serves::Function(self)))
            .map(|subcommand| subcommand.name)
            .collect()
    }
}

/// What a hook does for the person.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Serves {
    Function(Function),
    /// Keeps Council's own state or tells the person about the install — no function of its own.
    Housekeeping,
    /// Runs only in a task container of Council, where the agent is Claude Code.
    TaskOnly,
}

impl Serves {
    pub fn label(self) -> &'static str {
        match self {
            Serves::Function(function) => function.id(),
            Serves::Housekeeping => "housekeeping",
            Serves::TaskOnly => "task-only",
        }
    }
}

/// How much of a function works in an agent.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Works,
    /// Some of its hooks, or parts of them, do not run there.
    Partly,
    /// None of its hooks run there, and the agent is why.
    Absent,
    /// None of its hooks run there, and Council has not established or built them yet.
    NotYet,
    /// Every hook is registered, and none was ever seen running in a live agent.
    Unchecked,
}

impl State {
    pub fn label(self) -> &'static str {
        match self {
            State::Works => "works",
            State::Partly => "partly",
            State::Absent => "absent",
            State::NotYet => "not-yet",
            State::Unchecked => "unchecked",
        }
    }
}

/// One function in one agent: how much of it works, and the technical reasons for what does not.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Standing {
    pub function: Function,
    pub state: State,
    pub why: Vec<String>,
}

/// Every function in an agent whose hooks Council installed: what its adapter lacks (`<hook>` or
/// `<hook>:<part>`), and whether that adapter was ever checked live.
pub fn standing(lacks: &[(String, Gap, String)], checked_live: bool) -> Vec<Standing> {
    ALL.iter()
        .map(|&function| standing_of(function, lacks, checked_live))
        .collect()
}

fn standing_of(
    function: Function,
    lacks: &[(String, Gap, String)],
    checked_live: bool,
) -> Standing {
    let hooks = function.hooks();
    let serves = |key: &str| hooks.contains(&key.split(':').next().unwrap_or(key));
    let mine: Vec<&(String, Gap, String)> = lacks.iter().filter(|(key, ..)| serves(key)).collect();
    let whole = hooks
        .iter()
        .filter(|hook| mine.iter().any(|(key, ..)| key == *hook))
        .count();
    let state = if mine.is_empty() {
        if checked_live {
            State::Works
        } else {
            State::Unchecked
        }
    } else if whole < hooks.len() {
        State::Partly
    } else if mine.iter().any(|(_, gap, _)| *gap == Gap::Council) {
        State::NotYet
    } else {
        State::Absent
    };
    let why = mine
        .iter()
        .map(|(key, gap, why)| technical(key, *gap, why))
        .collect();
    Standing {
        function,
        state,
        why,
    }
}

/// Every function in an agent found on this machine, from what its adapter lacks; the adapter is
/// checked live unless the agent's whole hooks level says otherwise (`adapters::unverified`).
pub fn of_agent(agent: &crate::agents_here::Found) -> Vec<Standing> {
    let checked_live = !agent.lacks.iter().any(|(key, ..)| key == "hooks");
    standing(&agent.lacks, checked_live)
}

/// A lack as the person reads it: which hook (or part of one) does not run, WHOSE shortfall that is,
/// and why. The side used to be thrown away here, so the screen could only blame the agent for
/// everything that does not run there (HK-7.47).
pub fn technical(key: &str, gap: Gap, why: &str) -> String {
    let whose = match gap {
        Gap::Agent => "the agent's own limit",
        Gap::Council => "AI Council's to do",
    };
    match key.split_once(':') {
        Some((hook, part)) => format!("{hook} hook (without {part}) — {whose}: {why}"),
        None => format!("{key} hook — {whose}: {why}"),
    }
}
