//! A target's steps, run in this process: Claude Code's own steps (`install/claude_code/`), or the
//! pieces the registry describes (`install/pieces/`). A step that fails is named and the next goes
//! on: one agent's refused file never stops Council from going into the others.

use serde_json::Value;

use super::Run;
use crate::agents;
use crate::agents_here::Found;
use crate::env::Env;
use crate::install::{claude_code, pieces};

pub enum Step {
    Install,
    Describe,
    Uninstall,
}

/// Every found agent the registry gives a target, installed; where the agents are not known,
/// Claude Code alone — the one agent this installer served before it had a registry — and that is
/// said.
pub fn install_found(env: &Env, run: &Run, found: Option<&[Found]>) {
    let Some(found) = found else {
        eprintln!("[warn] without the hook program the agents on this machine are not known, so Council is");
        eprintln!("       installed into Claude Code alone, the one agent it served before it had a registry.");
        target(env, run, claude_code::AGENT, "Claude Code", &Step::Install);
        return;
    };
    for agent in found.iter().filter(|agent| !agent.levels.is_empty()) {
        target(env, run, &agent.id, &agent.name, &Step::Install);
    }
}

/// The id and name of every agent the registry gives a target, in its order.
pub fn every_target() -> Vec<(String, String)> {
    let table = agents::checked().unwrap_or(Value::Null);
    let rows = table["agents"].as_array().cloned().unwrap_or_default();
    rows.iter()
        .filter(|agent| agent["install"]["target"].is_string())
        .map(|agent| {
            let field = |name: &str| agent[name].as_str().unwrap_or_default().to_owned();
            (field("id"), field("name"))
        })
        .collect()
}

/// `(id, name, why)` of every agent Council no longer supports: their targets only take out.
pub fn retired() -> Vec<(String, String, String)> {
    crate::agents_retired::every()
}

/// One step of one agent's target; its failure is said, never passed on.
pub fn target(env: &Env, run: &Run, id: &str, name: &str, step: &Step) -> i32 {
    let rc = if id == claude_code::AGENT {
        claude_code_step(env, run, step)
    } else {
        let args = match step {
            Step::Install => vec![
                "install".to_owned(),
                "--mcp-url".to_owned(),
                run.mcp_url(env),
            ],
            Step::Describe => vec!["describe".to_owned()],
            Step::Uninstall => vec!["uninstall".to_owned()],
        };
        pieces::run(env, id, &args)
    };
    match step {
        _ if rc == 0 => {}
        Step::Install => eprintln!(
            "[warn] {name}: a piece above was not written; the rest of Council is in place"
        ),
        Step::Uninstall => {
            eprintln!("[warn] {name}: taking Council out stopped with exit {rc}; see above")
        }
        Step::Describe => {}
    }
    rc
}

/// Claude Code's steps, in the order its target always had: the commands' and the skill's links,
/// the hook registrations, the MCP server — the last two told the endpoint, because hooks that call
/// mcp-server reach it at `<endpoint>/hooks/<name>`. The first failure is the target's.
fn claude_code_step(env: &Env, run: &Run, step: &Step) -> i32 {
    let link = run.link_args();
    let mcp = ["--mcp-url".to_owned(), run.mcp_url(env)];
    let steps: Vec<Vec<String>> = match step {
        Step::Install => vec![
            with("commands", &link),
            with("skill", &link),
            with("hooks", &mcp),
            with("mcp", &[mcp.as_slice(), link.as_slice()].concat()),
        ],
        Step::Describe => vec![with("describe", &link)],
        Step::Uninstall => vec![with("uninstall", &link)],
    };
    steps
        .iter()
        .map(|args| claude_code::run(env, args))
        .fold(0, |first, rc| if first == 0 { rc } else { first })
}

fn with(step: &str, rest: &[String]) -> Vec<String> {
    let mut args = vec![step.to_owned()];
    args.extend_from_slice(rest);
    args
}
