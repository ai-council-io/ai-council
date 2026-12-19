//! Check the public support table against the same registry and adapter gaps as the installer.
//! This checks declared coverage, not live behavior on each platform.

use council_hooks::functions::{standing, Function, Standing, State};
use council_hooks::{adapters, agents::TABLE};
use serde_json::Value;
use std::path::Path;

fn score(functions: &[Standing]) -> String {
    let count = |state| functions.iter().filter(|f| f.state == state).count();
    let mut coverage = format!("{}/{}", count(State::Works), functions.len());
    let partial = count(State::Partly);
    if partial > 0 {
        coverage.push_str(&format!(" + {partial} partial"));
    }
    coverage
}

fn hook_cells(id: &str, installed: bool) -> (String, &'static str) {
    if !installed {
        return ("—".into(), "—");
    }
    let gaps: Vec<_> = adapters::lacks(id)
        .iter()
        .map(|(key, gap, why)| (key.to_string(), *gap, why.to_string()))
        .collect();
    let verified = adapters::unverified(id).is_none();
    let functions = standing(&gaps, verified);
    let coverage = if verified {
        score(&functions)
    } else {
        "Not verified".into()
    };
    let context = functions
        .iter()
        .find(|f| f.function == Function::FileKnowledge)
        .unwrap();
    let label = match context.state {
        State::Works => "Yes",
        State::Partly => "Partial",
        State::Absent | State::NotYet => "—",
        State::Unchecked => "Not verified",
    };
    (coverage, label)
}

fn check_agent(root: &Path, rows: &[&str], agent: &Value) {
    let name = agent["name"].as_str().unwrap();
    let levels = agent["install"]["levels"].as_array().unwrap();
    let installs = |level: &str| levels.iter().any(|entry| entry == level);
    let (hooks, context) = hook_cells(agent["id"].as_str().unwrap(), installs("hooks"));
    let mcp = if installs("mcp") { "Yes" } else { "—" };
    let expected = format!("> {name} | {hooks} | {context} | {mcp} |");
    let row = rows
        .iter()
        .find(|r| r.ends_with(&expected))
        .unwrap_or_else(|| {
            panic!("missing or outdated README row for {name}, expected {expected}")
        });
    assert!(
        row.contains("<img src=\"docs/images/agents/"),
        "missing logo for {name}"
    );
    for attribute in ["src", "srcset"] {
        for value in row.split(&format!("{attribute}=\"")).skip(1) {
            let path = value.split('"').next().unwrap();
            assert!(root.join(path).is_file(), "missing {path} for {name}");
        }
    }
}

#[test]
fn readme_matches_every_agent_the_installer_supports() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let readme = std::fs::read_to_string(root.join("README.md")).unwrap();
    let (_, table) = readme
        .split_once("| Agent | Hooks | File context | MCP |\n")
        .expect("agent support table");
    let rows: Vec<_> = table
        .lines()
        .skip(1)
        .take_while(|line| line.starts_with('|'))
        .collect();
    let registry: Value = serde_json::from_str(TABLE).unwrap();
    let agents = registry["agents"].as_array().unwrap();
    assert_eq!(rows.len(), agents.len());
    for agent in agents {
        check_agent(root, &rows, agent);
    }
}
