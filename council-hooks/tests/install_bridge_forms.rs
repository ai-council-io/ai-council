//! Council's MCP bridge in the agents' own stdio forms (HK-7.43, batch 3b). Each agent was measured to
//! start a stdio server in its working folder (opencode 2.3.2, Kilo Code 7.8.40, Crush 0.104.0, pi
//! 1.6.0, oh-my-pi 19.1.0, Goose 1.61.1), so the bridge names the tree there; each names the parts of
//! the entry its own way (`install.mcp.stdio`): opencode and Kilo take the whole command line as one
//! `command` array and the variables as `environment`, Goose `cmd` and `envs`. Hermes stays remote:
//! its servers live in one gateway process for all its sessions, started in HOME, without roots.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_bridge_forms_test";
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
        for (dir, file) in [
            ("kilo_plugin", "ai-council.js"),
            ("pi_extension", "ai-council.js"),
            ("opencode_plugin", "ai-council.js"),
        ] {
            fs::create_dir_all(package.join(dir)).unwrap();
            fs::write(package.join(dir).join(file), "// plugin\n").unwrap();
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

    fn read(&self, place: &str) -> String {
        fs::read_to_string(self.home().join(place)).unwrap_or_default()
    }

    fn json(&self, place: &str) -> Value {
        serde_json::from_str(&self.read(place)).unwrap_or_else(|_| panic!("{place} is not JSON"))
    }

    fn install(&self, agent: &str) -> (i32, String) {
        let out = self
            .sandbox
            .program(&["install", agent, "install", "--mcp-url", URL]);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        (out.status.code().unwrap_or(-1), said)
    }

    fn ok(&self, agent: &str) -> String {
        let (code, said) = self.install(agent);
        assert_eq!(code, 0, "{said}");
        said
    }

    fn without_key(&mut self) {
        self.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    }
}

const OPENCODE: &str = ".config/opencode/opencode.jsonc";
const KILO: &str = ".config/kilo/kilo.jsonc";
const CRUSH: &str = ".config/crush/crush.json";
const PI: &str = ".pi/agent/mcp.json";
const OMP: &str = ".omp/agent/mcp.json";
const GOOSE: &str = ".config/goose/config.yaml";
const HERMES: &str = ".hermes/config.yaml";

fn env(token: &str) -> Value {
    json!({"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": token})
}

#[cfg(unix)]
#[test]
fn opencode_gets_the_bridge_as_one_command_line_with_its_environment() {
    let world = World::new();
    world.plant(OPENCODE, "{}\n");
    world.ok("opencode");
    let entry = &world.json(OPENCODE)["mcp"]["servers"]["ai-council"];
    assert_eq!(
        entry,
        &json!({"type": "local", "codemode": false,
                "command": [world.program(), "mcp-bridge"], "environment": env(KEY)})
    );
}

#[cfg(unix)]
#[test]
fn kilo_s_earlier_remote_key_goes_onto_the_bridge_and_without_any_the_bridge_names_the_variable() {
    let mut world = World::new();
    let remote = json!({"mcp": {"ai-council": {"type": "remote", "enabled": true, "url": URL,
                                                "headers": {"Authorization": "Bearer aic_earlier"}}}});
    world.plant(KILO, &remote.to_string());
    world.without_key();
    world.ok("kilo-code");
    let entry = || world.json(KILO)["mcp"]["ai-council"].clone();
    assert_eq!(
        entry(),
        json!({"type": "local", "enabled": true,
               "command": [world.program(), "mcp-bridge"], "environment": env("aic_earlier")})
    );
    world.ok("kilo-code");
    assert_eq!(
        entry()["environment"]["AI_COUNCIL_MCP_TOKEN"],
        "aic_earlier",
        "a run without a key keeps the one in the bridge's environment"
    );
    fs::remove_file(world.home().join(KILO)).unwrap();
    world.ok("kilo-code");
    assert_eq!(
        entry()["environment"]["AI_COUNCIL_MCP_TOKEN"],
        "{env:AI_COUNCIL_API_TOKEN}"
    );
}

#[cfg(unix)]
#[test]
fn crush_pi_and_oh_my_pi_get_the_bridge_as_command_args_and_env() {
    let world = World::new();
    let program = world.program();
    let bridge = |extra: Value| {
        let mut entry = extra;
        let fields = json!({"command": program, "args": ["mcp-bridge"], "env": env(KEY)});
        entry
            .as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        entry
    };
    for (agent, place, key, extra) in [
        ("crush", CRUSH, "mcp", json!({"type": "stdio"})),
        ("pi", PI, "mcpServers", json!({"exposure": "direct"})),
        ("oh-my-pi", OMP, "mcpServers", json!({"type": "stdio"})),
    ] {
        world.ok(agent);
        assert_eq!(
            world.json(place)[key]["ai-council"],
            bridge(extra),
            "{agent}"
        );
    }
}

/// The lines of Goose's bridge extension that matter, as the YAML writer puts them.
fn goose_bridge_lines(program: &str, key: &str) -> Vec<String> {
    vec![
        "  ai-council:".to_owned(),
        "    type: \"stdio\"".to_owned(),
        format!("    cmd: \"{program}\""),
        "    args: [\"mcp-bridge\"]".to_owned(),
        "    envs:".to_owned(),
        format!("      AI_COUNCIL_MCP_URL: \"{URL}\""),
        format!("      AI_COUNCIL_MCP_TOKEN: \"{key}\""),
    ]
}

#[cfg(unix)]
#[test]
fn goose_gets_the_bridge_as_a_stdio_extension_and_keeps_the_key_of_its_earlier_remote_one() {
    let mut world = World::new();
    let person = "GOOSE_PROVIDER: openai\nextensions:\n  mine:\n    enabled: true\n    type: stdio\n    cmd: mine\n";
    let earlier = "  ai-council:\n    enabled: true\n    type: streamable_http\n    name: ai-council\n    \
                   uri: \"http://council.example/mcp\"\n    headers:\n      Authorization: \"Bearer aic_earlier\"\n";
    world.plant(GOOSE, &format!("{person}{earlier}"));
    world.without_key();
    world.ok("goose");
    let text = world.read(GOOSE);
    assert!(text.starts_with(person), "the person's lines stay: {text}");
    let block = &text[person.len()..];
    for line in goose_bridge_lines(&world.program(), "aic_earlier") {
        assert!(
            block.lines().any(|have| have == line),
            "{line:?} in {block}"
        );
    }
    assert!(
        !block.contains("uri:") && !block.contains("Authorization"),
        "{block}"
    );
    world.ok("goose");
    assert_eq!(
        world.read(GOOSE),
        text,
        "a second run without a key changes nothing"
    );
}

#[cfg(unix)]
#[test]
fn goose_without_any_key_gets_no_server_it_does_not_expand_variables() {
    let mut world = World::new();
    world.plant(GOOSE, "GOOSE_PROVIDER: openai\n");
    world.without_key();
    let (code, said) = world.install("goose");
    assert_eq!(code, 1, "{said}");
    assert!(said.contains("no API key was given"), "{said}");
    assert_eq!(world.read(GOOSE), "GOOSE_PROVIDER: openai\n");
}

#[cfg(unix)]
#[test]
fn hermes_stays_remote_and_says_why() {
    let world = World::new();
    world.plant(HERMES, "model:\n  default: m\n");
    world.ok("hermes");
    let text = world.read(HERMES);
    assert!(
        text.contains("    url: \"http://council.example/mcp\""),
        "{text}"
    );
    assert!(!text.contains("mcp-bridge"), "{text}");
    let out = world.sandbox.program(&["install", "hermes", "describe"]);
    let said = stdout(&out);
    assert!(
        said.contains("could not name the tree"),
        "the install says why Hermes is not on the bridge: {said}"
    );
}
