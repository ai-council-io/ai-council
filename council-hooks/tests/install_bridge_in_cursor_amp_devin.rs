//! Council's MCP bridge in Cursor, Amp and Devin (HK-7.43, batch 3d). None of the three takes a turn
//! without an account, but each starts its stdio servers without one — `cursor-agent mcp list`
//! (Cursor CLI 2026.12.02), `amp mcp doctor` (Amp 0.0.1796227245), `devin acp` with a new session
//! (Devin CLI 3000.16.11) — and each starts them in its own process's folder, so the bridge names
//! the tree there.
//!
//! Without a key the entry names the variable in the agent's own expansion: all three expand it in
//! the server's `env` (`${env:VAR}` in Cursor and Devin, `${VAR}` in Amp). Cursor hands its servers
//! no environment of its own beyond `HOME`, `PATH` and `LC_CTYPE`, so the variable in the entry is
//! the only road to the person's key there.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_bridge_3d_test";
const URL: &str = "http://council.example/mcp";

struct World {
    sandbox: Sandbox,
}

impl World {
    fn new() -> Self {
        let mut sandbox = Sandbox::new();
        sandbox.set("AI_COUNCIL_API_TOKEN", KEY);
        let world = Self { sandbox };
        let package = world.home().join(".claude/hooks/ai-council-conventions");
        fs::create_dir_all(package.join("skills/ai-council")).unwrap();
        fs::write(package.join("skills/ai-council/SKILL.md"), "the skill\n").unwrap();
        fs::create_dir_all(package.join("amp_plugin")).unwrap();
        fs::write(package.join("amp_plugin/ai-council.js"), "// plugin\n").unwrap();
        let program = PathBuf::from(world.program());
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        support::write_executable(&program, "#!/bin/sh\n");
        world
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
    }

    fn program(&self) -> String {
        self.home()
            .join(".claude/hooks/ai-council-bin/council-hooks")
            .display()
            .to_string()
    }

    fn plant(&self, place: &str, text: &str) {
        let path = self.home().join(place);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    fn server(&self, place: &str, key: &str) -> Value {
        let text = fs::read_to_string(self.home().join(place)).unwrap_or_default();
        let doc = Value::Object(council_hooks::install::jsonc::loads(&text).unwrap());
        doc[key]["ai-council"].clone()
    }

    fn ok(&self, agent: &str) -> String {
        let out = self
            .sandbox
            .program(&["install", agent, "install", "--mcp-url", URL]);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{agent}: {said}");
        said
    }

    fn without_key(&mut self) {
        self.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    }

    fn bridge(&self, env: Value) -> Value {
        json!({"command": self.program(), "args": ["mcp-bridge"], "env": env})
    }
}

/// Each agent: its MCP file, the key its servers live under, and the variable in its own expansion.
const AGENTS: [(&str, &str, &str, &str); 3] = [
    (
        "cursor",
        ".cursor/mcp.json",
        "mcpServers",
        "${env:AI_COUNCIL_API_TOKEN}",
    ),
    (
        "amp",
        ".config/amp/settings.json",
        "amp.mcpServers",
        "${AI_COUNCIL_API_TOKEN}",
    ),
    (
        "devin",
        ".config/devin/mcp_config.json",
        "mcpServers",
        "${env:AI_COUNCIL_API_TOKEN}",
    ),
];

#[cfg(unix)]
#[test]
fn each_of_the_three_gets_the_bridge() {
    let world = World::new();
    for (agent, place, key, _) in AGENTS {
        world.ok(agent);
        let env = json!({"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": KEY});
        assert_eq!(world.server(place, key), world.bridge(env), "{agent}");
    }
}

#[cfg(unix)]
#[test]
fn without_a_key_the_bridge_names_the_variable_in_the_agent_s_own_expansion() {
    let mut world = World::new();
    world.without_key();
    for (agent, place, key, variable) in AGENTS {
        let said = world.ok(agent);
        let env = json!({"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": variable});
        assert_eq!(world.server(place, key), world.bridge(env), "{agent}");
        assert!(
            said.contains("sends the one in $AI_COUNCIL_API_TOKEN"),
            "{agent}: {said}"
        );
    }
}

#[cfg(unix)]
#[test]
fn an_earlier_remote_entry_s_key_goes_onto_the_bridge() {
    let mut world = World::new();
    world.without_key();
    let earlier = |key: &str| {
        json!({key: {"ai-council": {"url": URL, "headers": {"Authorization": "Bearer aic_earlier"}}}})
            .to_string()
    };
    for (agent, place, key, _) in AGENTS {
        world.plant(place, &earlier(key));
        world.ok(agent);
        let env = json!({"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": "aic_earlier"});
        assert_eq!(world.server(place, key), world.bridge(env), "{agent}");
    }
}

#[cfg(unix)]
#[test]
fn devin_tells_the_person_an_editor_names_the_tree_only_from_the_project_s_folder() {
    let world = World::new();
    let out = world.sandbox.program(&["install", "devin", "describe"]);
    let said = stdout(&out);
    assert!(said.contains("editor starts devin acp"), "{said}");
}
