//! The subcommands, in one table. `describe` reads the same table that dispatches, so what the
//! program says it does cannot drift from what it does.
//!
//! A hook runs as `council-hooks --agent <id> <hook>`: the registration names the agent, and the
//! agent's adapter reads the payload (HK-7.7). A hook without `--agent` is refused — there is no
//! road that guesses the agent. An unknown subcommand or a refused hook exits 1, never 2: a
//! PreToolUse hook that exits 2 blocks the agent's call.

use std::time::Duration;

use serde_json::{json, Map, Value};

use crate::adapters;
use crate::env::Env;
use crate::functions::{Function, Serves};
use crate::hook::Hook;
use crate::places::{self, Places};
use crate::state;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    /// Not a hook: answers a person or a test.
    Service,
    /// The agent waits for it, because its output or exit code changes what happens next.
    Injected,
    /// Nothing downstream reads it: it hands its work off and exits.
    FireAndForget,
}

impl Mode {
    pub fn label(self) -> &'static str {
        match self {
            Mode::Service => "service",
            Mode::Injected => "injected",
            Mode::FireAndForget => "fire-and-forget",
        }
    }
}

type ServiceRun = fn(&Env, &[String]) -> i32;
type HookRun = fn(&Hook, &[String]) -> i32;

#[derive(Clone, Copy)]
enum Kind {
    Service(ServiceRun),
    /// A hook, its mode — never `Mode::Service` — and the longest it may wait on its way: the
    /// allowance its module starts its budget from, which `describe` reports so a registration's
    /// timeout can be checked against it. `None` for a hook that waits on nothing. First, what the
    /// hook does for the person (`functions`): a hook nobody placed does not build.
    Hook(Serves, Mode, Option<Duration>, HookRun),
}

pub struct Subcommand {
    pub name: &'static str,
    kind: Kind,
}

impl Subcommand {
    pub fn mode(&self) -> Mode {
        match self.kind {
            Kind::Service(_) => Mode::Service,
            Kind::Hook(_, mode, ..) => mode,
        }
    }

    pub fn waits(&self) -> Option<Duration> {
        match self.kind {
            Kind::Service(_) => None,
            Kind::Hook(_, _, waits, _) => waits,
        }
    }

    /// What the hook does for the person; `None` for a service subcommand.
    pub fn serves(&self) -> Option<Serves> {
        match self.kind {
            Kind::Service(_) => None,
            Kind::Hook(serves, ..) => Some(serves),
        }
    }

    pub fn is_hook(&self) -> bool {
        matches!(self.kind, Kind::Hook(..))
    }
}

pub const SUBCOMMANDS: &[Subcommand] = &[
    Subcommand {
        name: "version",
        kind: Kind::Service(version),
    },
    Subcommand {
        name: "places",
        kind: Kind::Service(places_command),
    },
    // One place of the program's state, for a smoke leg or a test that must not spell its path.
    Subcommand {
        name: "place",
        kind: Kind::Service(crate::place::run),
    },
    Subcommand {
        name: "written-paths",
        kind: Kind::Service(crate::written::command),
    },
    // The file a tool call is about, as the context hook reads it; payload on stdin. For the tests.
    Subcommand {
        name: "call-file",
        kind: Kind::Service(call_file_command),
    },
    // The hooks of one event, run from a hook file of Council's (Cline's one file per event).
    Subcommand {
        name: crate::hook_file::SUBCOMMAND,
        kind: Kind::Service(crate::hook_file::run),
    },
    // A developer's instrument, registered by hand, never by the installer (AF-350).
    Subcommand {
        name: "channel-probe",
        kind: Kind::Service(crate::channel_probe::run),
    },
    Subcommand {
        name: "describe",
        kind: Kind::Service(describe),
    },
    Subcommand {
        name: "agents",
        kind: Kind::Service(crate::agents::run),
    },
    // The stdio MCP server a client is registered with: the bridge to Council's mcp-server (HK-3.4).
    Subcommand {
        name: "mcp-bridge",
        kind: Kind::Service(crate::bridge::run),
    },
    // The install's check against Council, detached by `self-update` and by a bridge told to (HK-D21).
    Subcommand {
        name: crate::hooks::self_update::CHECK,
        kind: Kind::Service(crate::hooks::self_update::check_service),
    },
    // The project the hooks find for a directory and the gateway's answer to their key, for a stand.
    Subcommand {
        name: "project-of",
        kind: Kind::Service(crate::project_of::run),
    },
    // The material for `review_local_changes` (source I5), run by the agent in its checkout.
    Subcommand {
        name: "local-review-material",
        kind: Kind::Service(crate::review_material::run),
    },
    Subcommand {
        name: "context",
        kind: Kind::Hook(
            Serves::Function(Function::FileKnowledge),
            Mode::Injected,
            Some(crate::hooks::context::BUDGET),
            crate::hooks::context::run,
        ),
    },
    Subcommand {
        name: "kb-gate",
        kind: Kind::Hook(
            Serves::Function(Function::KnowledgeFirst),
            Mode::Injected,
            Some(crate::hooks::kb_gate::BUDGET),
            crate::hooks::kb_gate::run,
        ),
    },
    Subcommand {
        name: "kb-marker",
        kind: Kind::Hook(
            Serves::Function(Function::KnowledgeFirst),
            Mode::Injected,
            Some(crate::hooks::kb_marker::BUDGET),
            crate::hooks::kb_marker::run,
        ),
    },
    Subcommand {
        name: "knowledge-read",
        kind: Kind::Hook(
            Serves::Function(Function::FileKnowledge),
            Mode::Injected,
            None,
            crate::hooks::knowledge_read::run,
        ),
    },
    Subcommand {
        name: "recall-trigger",
        kind: Kind::Hook(
            Serves::Function(Function::FileKnowledge),
            Mode::Injected,
            Some(crate::hooks::recall_trigger::BUDGET),
            crate::hooks::recall_trigger::run,
        ),
    },
    Subcommand {
        name: "deliver-to-agent",
        kind: Kind::Hook(
            Serves::Function(Function::Rules),
            Mode::Injected,
            Some(crate::hooks::deliver_to_agent::BUDGET),
            crate::hooks::deliver_to_agent::run,
        ),
    },
    Subcommand {
        name: "update-notice",
        kind: Kind::Hook(
            Serves::Function(Function::Updates),
            Mode::Injected,
            None,
            crate::hooks::update_notice::run,
        ),
    },
    Subcommand {
        name: "cleanup-dedup",
        kind: Kind::Hook(
            Serves::Housekeeping,
            Mode::Injected,
            None,
            crate::hooks::cleanup_dedup::run,
        ),
    },
    Subcommand {
        name: "session-marker",
        kind: Kind::Hook(
            Serves::Housekeeping,
            Mode::Injected,
            None,
            crate::hooks::session_marker::run,
        ),
    },
    Subcommand {
        name: "project-conventions",
        kind: Kind::Hook(
            Serves::Function(Function::Rules),
            Mode::Injected,
            Some(crate::hooks::project_conventions::BUDGET),
            crate::hooks::project_conventions::run,
        ),
    },
    Subcommand {
        name: "completion-check",
        kind: Kind::Hook(
            Serves::Function(Function::Checklist),
            Mode::Injected,
            Some(crate::hooks::completion_check::BUDGET),
            crate::hooks::completion_check::run,
        ),
    },
    Subcommand {
        name: "doc-reminder",
        kind: Kind::Hook(
            Serves::Function(Function::DocReminder),
            Mode::Injected,
            None,
            crate::hooks::doc_reminder::run,
        ),
    },
    Subcommand {
        name: "task-note",
        kind: Kind::Hook(
            Serves::TaskOnly,
            Mode::Injected,
            Some(crate::hooks::task_note::ALLOWANCE),
            crate::hooks::task_note::run,
        ),
    },
    Subcommand {
        name: "workspace-env-urls",
        kind: Kind::Hook(
            Serves::TaskOnly,
            Mode::Injected,
            Some(crate::hooks::workspace_env_urls::ALLOWANCE),
            crate::hooks::workspace_env_urls::run,
        ),
    },
    Subcommand {
        name: "knowledge-tree",
        kind: Kind::Hook(
            Serves::Function(Function::Activity),
            Mode::FireAndForget,
            None,
            crate::hooks::knowledge_tree::run,
        ),
    },
    Subcommand {
        name: "session-link",
        kind: Kind::Hook(
            Serves::Function(Function::Activity),
            Mode::FireAndForget,
            None,
            crate::hooks::session_link::run,
        ),
    },
    Subcommand {
        name: "reanalyze",
        kind: Kind::Hook(
            Serves::Function(Function::Reanalysis),
            Mode::FireAndForget,
            None,
            crate::hooks::reanalyze::run,
        ),
    },
    Subcommand {
        name: "finish-analysis",
        kind: Kind::Hook(
            Serves::Function(Function::Reanalysis),
            Mode::FireAndForget,
            None,
            crate::hooks::finish_analysis::run,
        ),
    },
    Subcommand {
        name: "knowledge-provenance",
        kind: Kind::Hook(
            Serves::Function(Function::Activity),
            Mode::FireAndForget,
            None,
            crate::hooks::knowledge_provenance::run,
        ),
    },
    // The person's line when the install is in trouble (Claude Code's SessionStart, HK-3.5).
    Subcommand {
        name: "install-status",
        kind: Kind::Hook(
            Serves::Housekeeping,
            Mode::Injected,
            None,
            crate::hooks::install_status::run,
        ),
    },
    // What this computer's install left, told to Council (HK-7.4, HK-D11); not a hook.
    Subcommand {
        name: "report-machine",
        kind: Kind::Service(crate::report_machine::run),
    },
    Subcommand {
        name: "install",
        kind: Kind::Service(crate::install::run),
    },
    Subcommand {
        name: "self-update",
        kind: Kind::Hook(
            Serves::Function(Function::Updates),
            Mode::FireAndForget,
            None,
            crate::hooks::self_update::run,
        ),
    },
    Subcommand {
        name: "agent-telemetry",
        kind: Kind::Hook(
            Serves::Function(Function::Activity),
            Mode::FireAndForget,
            None,
            crate::hooks::agent_telemetry::run,
        ),
    },
    Subcommand {
        name: "knowledge-render-report",
        kind: Kind::Hook(
            Serves::Function(Function::Activity),
            Mode::FireAndForget,
            None,
            crate::hooks::knowledge_render_report::run,
        ),
    },
];

/// `args` without the program's own name: `[--agent <id>] <subcommand> [args…]`.
pub fn run(env: &Env, args: &[String]) -> i32 {
    let (agent, args) = match args {
        [flag, id, rest @ ..] if flag == "--agent" => (Some(id.as_str()), rest),
        [flag] if flag == "--agent" => {
            eprintln!("council-hooks: --agent needs an agent id\n{}", usage());
            return 1;
        }
        _ => (None, args),
    };
    let Some(name) = args.first() else {
        eprintln!("{}", usage());
        return 1;
    };
    let Some(subcommand) = SUBCOMMANDS
        .iter()
        .find(|subcommand| subcommand.name == name)
    else {
        eprintln!("council-hooks: unknown subcommand {name:?}\n{}", usage());
        return 1;
    };
    match subcommand.kind {
        Kind::Service(run) => run(env, &args[1..]),
        Kind::Hook(_, _, _, run) => run_hook(env, agent, name, run, &args[1..]),
    }
}

fn run_hook(env: &Env, agent: Option<&str>, name: &str, run: HookRun, args: &[String]) -> i32 {
    let Some(id) = agent else {
        eprintln!(
            "council-hooks {name}: this registration does not name its agent. A hook runs as \
             \"council-hooks --agent <id> {name}\" (the ids: council-hooks agents); install \
             Council's hooks again (install-hooks.sh) to rewrite the registration."
        );
        return 1;
    };
    match adapters::for_agent(id) {
        Ok((agent, dialect)) => {
            let hook = Hook::new(env, agent, dialect);
            let refuses = hook.failure_refuses();
            crate::hook::guarded(refuses, name, || run(&hook, args))
        }
        Err(why) => {
            eprintln!("council-hooks {name}: {why}");
            1
        }
    }
}

fn usage() -> String {
    let names: Vec<&str> = SUBCOMMANDS
        .iter()
        .map(|subcommand| subcommand.name)
        .collect();
    format!("usage: council-hooks [--agent <id>] <{}>", names.join("|"))
}

fn version(_env: &Env, _args: &[String]) -> i32 {
    println!(
        "council-hooks {} {}",
        env!("CARGO_PKG_VERSION"),
        env!("COUNCIL_HOOKS_TARGET")
    );
    0
}

/// The hook subcommands, their modes, what each does for the person (`serves`) and, for a hook
/// that waits, how long it may (`waits_s`); service subcommands are not hooks.
fn describe(_env: &Env, _args: &[String]) -> i32 {
    let hooks: Vec<Value> = SUBCOMMANDS
        .iter()
        .filter(|subcommand| subcommand.is_hook())
        .map(|subcommand| {
            let mut hook = json!({"name": subcommand.name, "mode": subcommand.mode().label()});
            if let Some(serves) = subcommand.serves() {
                hook["serves"] = Value::from(serves.label());
            }
            if let Some(waits) = subcommand.waits() {
                hook["waits_s"] = Value::from(waits.as_secs());
            }
            hook
        })
        .collect();
    println!("{}", json!({ "hooks": hooks }));
    0
}

/// Where the program keeps things: each place's default in this environment, where it resolves
/// to now, and with `--session ID` the directory that session's state would live in. It names
/// places only; nothing is created.
fn places_command(env: &Env, args: &[String]) -> i32 {
    let as_text = |path: std::path::PathBuf| Value::from(path.to_string_lossy().into_owned());
    let mut defaults = Map::new();
    let mut resolved = Map::new();
    for name in places::ALL {
        defaults.insert(name.to_owned(), as_text(places::default_of(env, name)));
        resolved.insert(name.to_owned(), as_text(places::resolved(env, name)));
    }
    let mut out = json!({ "defaults": defaults, "resolved": resolved });
    if let [flag, id] = args {
        if flag == "--session" {
            let root = Places::resolve(env).state_root;
            out["session_dir"] = as_text(state::session_dir(&root, id));
        }
    }
    println!("{out}");
    0
}

fn call_file_command(env: &Env, _args: &[String]) -> i32 {
    let payload = crate::hook::read_stdin();
    let cwd = std::env::current_dir().unwrap_or_default();
    println!("{}", crate::call_file::of_call(&payload, env, &cwd));
    0
}
