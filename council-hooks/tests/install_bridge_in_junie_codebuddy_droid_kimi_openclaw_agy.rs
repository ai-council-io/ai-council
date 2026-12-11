//! Council's MCP bridge in Junie, CodeBuddy, Factory Droid, Kimi Code, OpenClaw and Antigravity
//! (HK-7.43, batch 3c). Each was measured to start a stdio server in its working folder (Junie only
//! in a trusted project) — Droid 1.25.0, CodeBuddy 2.188.1, Kimi Code 2.8.1, Junie 26.11.4,
//! OpenClaw 2026.12.1, agy 1.5.24 — so the bridge names the tree there.
//!
//! Without a key the entry needs a way to the person's: Droid, CodeBuddy, Junie and OpenClaw expand
//! `${VAR}` in the server's `env`, so the entry names the variable; Kimi and agy expand nothing there
//! but hand the server their own environment, where the bridge reads `AI_COUNCIL_API_TOKEN` itself
//! (`install.mcp.inherits_environment`), so the entry carries no key at all.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_bridge_3c_test";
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
        fs::create_dir_all(package.join("openclaw_plugin")).unwrap();
        for file in ["index.js", "package.json", "openclaw.plugin.json"] {
            fs::write(package.join("openclaw_plugin").join(file), "{}\n").unwrap();
        }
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

    fn server(&self, place: &str, key: &[&str]) -> Value {
        let text = fs::read_to_string(self.home().join(place)).unwrap_or_default();
        let mut here = Value::Object(council_hooks::install::jsonc::loads(&text).unwrap());
        for part in key {
            here = here[*part].clone();
        }
        here["ai-council"].clone()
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
}

/// Each agent: its MCP file, the key its servers live under, the fields its stdio entry carries
/// besides the bridge's own, and whether it expands `${VAR}` in the server's `env`.
const AGENTS: [(&str, &str, &[&str], &str, bool); 6] = [
    ("junie", ".junie/mcp/mcp.json", &["mcpServers"], "{}", true),
    (
        "codebuddy",
        ".codebuddy/.mcp.json",
        &["mcpServers"],
        "{\"type\": \"stdio\"}",
        true,
    ),
    (
        "factory-droid",
        ".factory/mcp.json",
        &["mcpServers"],
        "{\"type\": \"stdio\"}",
        true,
    ),
    (
        "openclaw",
        ".openclaw/openclaw.json",
        &["mcp", "servers"],
        "{}",
        true,
    ),
    (
        "kimi-code",
        ".kimi-code/mcp.json",
        &["mcpServers"],
        "{}",
        false,
    ),
    (
        "antigravity",
        ".gemini/config/mcp_config.json",
        &["mcpServers"],
        "{}",
        false,
    ),
];

fn bridge(world: &World, extra: &str, env: Value) -> Value {
    let mut entry: Value = serde_json::from_str(extra).unwrap();
    let fields = json!({"command": world.program(), "args": ["mcp-bridge"], "env": env});
    entry
        .as_object_mut()
        .unwrap()
        .extend(fields.as_object().unwrap().clone());
    entry
}

#[cfg(unix)]
#[test]
fn each_of_the_six_gets_the_bridge_in_its_own_stdio_form() {
    let world = World::new();
    for (agent, place, key, extra, _) in AGENTS {
        world.ok(agent);
        let env = json!({"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": KEY});
        assert_eq!(
            world.server(place, key),
            bridge(&world, extra, env),
            "{agent}"
        );
    }
}

#[cfg(unix)]
#[test]
fn without_a_key_the_bridge_names_the_variable_or_reads_the_agent_s_environment() {
    let mut world = World::new();
    world.without_key();
    for (agent, place, key, extra, expands) in AGENTS {
        let said = world.ok(agent);
        let entry = world.server(place, key);
        if expands {
            let env = json!({"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": "${AI_COUNCIL_API_TOKEN}"});
            assert_eq!(entry, bridge(&world, extra, env), "{agent}");
            assert!(
                said.contains("sends the one in $AI_COUNCIL_API_TOKEN"),
                "{agent}: {said}"
            );
        } else {
            let env = json!({"AI_COUNCIL_MCP_URL": URL});
            assert_eq!(
                entry,
                bridge(&world, extra, env),
                "{agent}: no variable it would not expand"
            );
            assert!(
                said.contains(
                    "the bridge reads the one in $AI_COUNCIL_API_TOKEN of the agent's environment"
                ),
                "{agent}: {said}"
            );
        }
    }
}

#[cfg(unix)]
#[test]
fn kimi_s_earlier_remote_key_goes_onto_the_bridge() {
    let mut world = World::new();
    let remote = json!({"mcpServers": {"ai-council": {"url": URL,
                                                       "headers": {"Authorization": "Bearer aic_earlier"}}}});
    world.plant(".kimi-code/mcp.json", &remote.to_string());
    world.without_key();
    world.ok("kimi-code");
    let env = json!({"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": "aic_earlier"});
    assert_eq!(
        world.server(".kimi-code/mcp.json", &["mcpServers"]),
        bridge(&world, "{}", env)
    );
}

#[cfg(unix)]
#[test]
fn junie_tells_the_person_the_tree_is_named_only_in_a_trusted_project() {
    let world = World::new();
    let out = world.sandbox.program(&["install", "junie", "describe"]);
    let said = stdout(&out);
    assert!(said.contains("a project Junie does not trust"), "{said}");
}
