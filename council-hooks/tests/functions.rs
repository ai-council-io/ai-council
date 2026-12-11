//! Council's functions in the person's words (`council_hooks::functions`): every function is served
//! by a hook of the program, every hook says what it serves, and an agent's standing is read off its
//! adapter's declaration — absent where the agent has no way, "not yet" where Council has not
//! established it, partly where some of it runs, unchecked where no live session ever ran it.

use council_hooks::adapters;
use council_hooks::cli::SUBCOMMANDS;
use council_hooks::functions::{standing, Function, Gap, State, ALL};
use serde_json::Value;

mod support;

fn lacks_of(id: &str) -> Vec<(String, Gap, String)> {
    adapters::lacks(id)
        .iter()
        .map(|(hook, gap, why)| ((*hook).to_owned(), *gap, (*why).to_owned()))
        .collect()
}

fn state_in(id: &str, function: Function, checked_live: bool) -> State {
    standing(&lacks_of(id), checked_live)
        .into_iter()
        .find(|it| it.function == function)
        .map(|it| it.state)
        .unwrap()
}

#[test]
fn every_function_is_served_by_a_hook_and_has_words() {
    for function in ALL {
        assert!(!function.hooks().is_empty(), "{function:?} has no hook");
        assert!(function.name().len() > 3 && function.what().ends_with('.'));
    }
    let ids: std::collections::BTreeSet<_> = ALL.iter().map(|f| f.id()).collect();
    assert_eq!(ids.len(), ALL.len(), "ids are distinct");
}

#[test]
fn every_hook_says_what_it_serves_in_describe() {
    let output = support::Sandbox::new().program(&["describe"]);
    let described: Value = serde_json::from_slice(&output.stdout).unwrap();
    let hooks = described["hooks"].as_array().unwrap();
    assert_eq!(
        hooks.len(),
        SUBCOMMANDS.iter().filter(|it| it.is_hook()).count()
    );
    for hook in hooks {
        assert!(hook["serves"].is_string(), "{hook}");
    }
}

#[test]
fn an_agent_with_nothing_lacking_works_whole() {
    for function in ALL {
        assert_eq!(state_in("claude-code", function, true), State::Works);
        assert_eq!(
            state_in("claude-code", function, false),
            State::Unchecked,
            "an adapter never checked live does not claim to work"
        );
    }
}

#[test]
fn the_standing_follows_what_the_adapter_lacks_and_why() {
    assert_eq!(
        state_in("hermes", Function::FileKnowledge, true),
        State::Absent,
        "Hermes hands a hook's text over once a turn — the agent's own limit"
    );
    assert_eq!(
        state_in("grok-build", Function::FileKnowledge, true),
        State::NotYet,
        "Grok's channel before a tool is not measured yet — Council's side"
    );
    assert_eq!(
        state_in("codex", Function::Activity, true),
        State::Works,
        "Codex hands a hook no session end, and the sweep now files one for every session Council \
         saw — late, which the cleanup line says, but the activity record is whole"
    );
    assert_eq!(state_in("codex", Function::Reanalysis, true), State::Works);
}

/// Whose shortfall each reason is, in the words the person reads: the agent's own limit, or
/// Council's to build. The screen used to blame the agent for everything that does not run there,
/// and a person told "the agent gives AI Council no way" about something Council has not built reads
/// Codex as worse than it is and does not see that updating Council fixes part of it (HK-7.47).
#[test]
fn a_reason_says_whether_the_agent_or_ai_council_is_the_one_short() {
    let reasons = |function: Function| -> String {
        standing(&lacks_of("codex"), true)
            .into_iter()
            .find(|it| it.function == function)
            .unwrap()
            .why
            .join("\n")
    };
    let knowledge_first = reasons(Function::KnowledgeFirst);
    assert!(
        knowledge_first.is_empty(),
        "the person's own waiver is read: {knowledge_first}"
    );
    let activity = reasons(Function::Activity);
    assert!(
        !activity.contains("file-reads"),
        "Codex reads through its shell and the program reads those reads for the activity \
         record now, so nothing there is Council's to do: {activity}"
    );
    assert!(
        !activity.contains("session-end"),
        "the sweep of abandoned sessions files the end of a session Codex ran, so the activity \
         record's end is no longer a lack — it is learned late, and the cleanup line says so: \
         {activity}"
    );
    let rules = reasons(Function::Rules);
    assert!(
        rules.is_empty(),
        "the rulebook goes over in pages the channel carries: {rules}"
    );
}

#[test]
fn a_lack_counts_only_against_the_function_its_hook_serves() {
    let lacks = vec![(
        "agent-telemetry:session-end".to_owned(),
        Gap::Agent,
        "no session end".to_owned(),
    )];
    let all = standing(&lacks, true);
    let partly: Vec<_> = all.iter().filter(|it| it.state != State::Works).collect();
    assert_eq!(partly.len(), 1, "{all:?}");
    assert_eq!(partly[0].function, Function::Activity);
    assert_eq!(partly[0].state, State::Partly);
    assert_eq!(
        partly[0].why,
        ["agent-telemetry hook (without session-end) — the agent's own limit: no session end"]
    );
}

#[test]
fn a_function_whose_every_hook_lacks_for_the_agent_is_absent() {
    let lacks: Vec<_> = Function::Reanalysis
        .hooks()
        .into_iter()
        .map(|hook| (hook.to_owned(), Gap::Agent, "no".to_owned()))
        .collect();
    let state = |lacks: &[(String, Gap, String)]| {
        standing(lacks, true)
            .into_iter()
            .find(|it| it.function == Function::Reanalysis)
            .unwrap()
            .state
    };
    assert_eq!(state(&lacks), State::Absent);
    let mut not_yet = lacks.clone();
    not_yet[0].1 = Gap::Council;
    assert_eq!(state(&not_yet), State::NotYet);
    assert_eq!(state(&lacks[1..]), State::Partly);
}

const REGISTRY: &str = include_str!("../agents.json");

/// Whether the registry registers `hook` for `agent` among its hooks: a row of `install.hooks.rows`,
/// or a hook a plugin's `install.hooks.events` runs.
fn registers(agent: &Value, hook: &str) -> bool {
    let hooks = &agent["install"]["hooks"];
    let rows = hooks["rows"].as_array().into_iter().flatten();
    let in_rows = rows.into_iter().any(|row| row["hook"] == hook);
    let events = hooks["events"].as_object().into_iter().flatten();
    let in_events = events.into_iter().any(|(_, hooks)| {
        hooks
            .as_array()
            .is_some_and(|all| all.iter().any(|h| h == hook))
    });
    in_rows || in_events
}

/// What an agent is told about `session-marker` is true of the registry: an agent whose Council MCP
/// goes through the bridge and whose hooks Council installs either registers `session-marker` (and
/// lacks nothing of it) or says why not — and never that its MCP goes over HTTP, which only an agent
/// whose registry entry is `http` may say (HK-7.43: the agents moved to the bridge kept that text).
#[test]
fn what_an_agent_is_told_about_its_session_marker_is_true_of_the_registry() {
    let registry: Value = serde_json::from_str(REGISTRY).unwrap();
    let wrong: Vec<String> = registry["agents"]
        .as_array()
        .unwrap()
        .iter()
        .flat_map(session_marker_untruths)
        .collect();
    assert!(wrong.is_empty(), "{wrong:#?}");
}

/// What `agent`'s adapter says about `session-marker` that its registry entry contradicts; nothing for
/// an agent whose hooks Council does not install or that has no Council MCP. A registration whose dialect
/// names no client process is one of them: the hook then writes no marker, and nothing says so.
fn session_marker_untruths(agent: &Value) -> Vec<String> {
    let id = agent["id"].as_str().unwrap();
    let install = &agent["install"];
    let hooks_installed = install["levels"]
        .as_array()
        .is_some_and(|l| l.iter().any(|l| l == "hooks"));
    let form = install["mcp"]["form"].as_str().unwrap_or("");
    if !hooks_installed || form.is_empty() {
        return Vec::new();
    }
    marker_claims(agent, id, form)
        .into_iter()
        .filter(|(untrue, _)| *untrue)
        .map(|(_, what)| format!("{id} (MCP form {form}): {what}"))
        .collect()
}

/// Each thing the adapter of `id` may get wrong about `session-marker`, and whether it does.
fn marker_claims(agent: &Value, id: &str, form: &str) -> [(bool, &'static str); 4] {
    let said: Vec<_> = lacks_of(id)
        .into_iter()
        .filter(|(hook, _, _)| hook == "session-marker")
        .collect();
    let registered = registers(agent, "session-marker");
    let names_its_client =
        adapters::for_agent(id).is_ok_and(|(_, dialect)| dialect.client().is_some());
    let says_http = said.iter().any(|(_, _, why)| why.contains("over HTTP"));
    [
        (
            registered && !said.is_empty(),
            "registers session-marker and lacks it",
        ),
        (
            !registered && form == "bridge" && said.is_empty(),
            "no session-marker, no word why",
        ),
        (says_http && form != "http", "says its MCP goes over HTTP"),
        (
            registered && !names_its_client,
            "registers session-marker, and its dialect names no client process",
        ),
    ]
}
