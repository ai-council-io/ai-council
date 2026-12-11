//! `council-hooks install openclaw …` (HK-7.35 part 12): OpenClaw's plugin is a package — `index.js`,
//! `package.json`, `openclaw.plugin.json` — and OpenClaw loads it only after the person consents once
//! (`openclaw plugins install --link <dir> --accept-capabilities`, measured on 2026.12.1). So Council puts
//! the package in a directory of its own outside OpenClaw's plugin roots, `<state>/ai-council`, writes
//! `registration.json` beside it and tells the person the one command; it never consents for them. The
//! MCP server goes into `openclaw.json`'s `mcp.servers` — Council's tools work without the consent — and
//! the rules into the default workspace's `AGENTS.md`.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_openclaw_install_test";
const URL: &str = "http://council.example/mcp";
const INDEX: &str = "// Council's OpenClaw plugin, as shipped\nexport default {};\n";
const PACKAGE: &str = "{\"name\": \"ai-council\"}\n";
const MANIFEST: &str = "{\"id\": \"ai-council\"}\n";
const DIR: &str = ".openclaw/ai-council";
const CONFIG: &str = ".openclaw/openclaw.json";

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
        fs::write(package.join("openclaw_plugin/index.js"), INDEX).unwrap();
        fs::write(package.join("openclaw_plugin/package.json"), PACKAGE).unwrap();
        fs::write(
            package.join("openclaw_plugin/openclaw.plugin.json"),
            MANIFEST,
        )
        .unwrap();
        let program = world.program();
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        support::write_executable(&program, "#!/bin/sh\n");
        world
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
    }

    fn program(&self) -> PathBuf {
        self.home()
            .join(".claude/hooks/ai-council-bin/council-hooks")
    }

    fn plant(&self, place: &str, text: &str) {
        let path = self.home().join(place);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    fn read(&self, place: &str) -> String {
        fs::read_to_string(self.home().join(place)).unwrap_or_default()
    }

    fn run(&self, step: &str) -> (Option<i32>, String) {
        let mut args = vec!["install", "openclaw", step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        (out.status.code(), said)
    }

    fn ok(&self, step: &str) -> String {
        let (code, said) = self.run(step);
        assert_eq!(code, Some(0), "{said}");
        said
    }
}

/// What the plugin reads beside itself, written as the program pretty-prints JSON.
fn registration(world: &World) -> String {
    let expected = json!({
        "program": world.program().display().to_string(),
        "agent": "openclaw",
        "timeout_s": 10,
        "hooks": {
            "plugin.setup": ["self-update"],
            "before_prompt_build": ["session-marker", "update-notice", "doc-reminder", "project-conventions", "agent-telemetry"],
            "after_tool_call": ["knowledge-tree", "knowledge-provenance", "session-link", "reanalyze",
                                "agent-telemetry"],
            "before_agent_finalize": ["finish-analysis", "knowledge-render-report"]
        }
    });
    let mut written = serde_json::to_string_pretty(&expected).unwrap();
    written.push('\n');
    written
}

#[test]
fn council_s_plugin_package_lies_in_a_directory_of_its_own_with_its_registration() {
    let world = World::new();
    let said = world.ok("install");
    assert_eq!(world.read(&format!("{DIR}/index.js")), INDEX);
    assert_eq!(world.read(&format!("{DIR}/package.json")), PACKAGE);
    assert_eq!(world.read(&format!("{DIR}/openclaw.plugin.json")), MANIFEST);
    assert_eq!(
        world.read(&format!("{DIR}/registration.json")),
        registration(&world)
    );
    assert!(
        !world.home().join(".openclaw/extensions").exists(),
        "OpenClaw's own plugin root is left alone: {said}"
    );
}

/// The consent is the person's: the install says the one command, and writes nothing that grants it.
#[test]
fn the_install_names_the_consent_and_does_not_give_it() {
    let world = World::new();
    world.ok("install");
    let said = world.ok("describe");
    assert!(
        said.contains("openclaw plugins install --link") && said.contains("--accept-capabilities"),
        "{said}"
    );
    let config: Value = serde_json::from_str(&world.read(CONFIG)).unwrap();
    assert_eq!(config.get("plugins"), None, "{config}");
}

#[test]
fn the_mcp_server_goes_into_openclaw_json_beside_the_person_s_settings() {
    let world = World::new();
    world.plant(
        CONFIG,
        "{\n  // the person's model\n  \"agents\": {\"defaults\": {\"model\": {\"primary\": \"x/y\"}}},\n}\n",
    );
    world.ok("install");
    let text = world.read(CONFIG);
    assert!(text.contains("// the person's model"), "{text}");
    assert!(text.contains("\"primary\": \"x/y\""), "{text}");
    let doc = Value::Object(council_hooks::install::jsonc::loads(&text).unwrap());
    assert_eq!(
        doc["mcp"]["servers"]["ai-council"],
        json!({"command": world.program().display().to_string(), "args": ["mcp-bridge"],
               "env": {"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": KEY}}),
        "the bridge, which OpenClaw starts in its working folder: {text}"
    );
}

/// JSON5 with unquoted keys is a file the program cannot edit member by member: refused, unchanged.
#[test]
fn a_json5_file_with_unquoted_keys_is_refused_and_left_as_it_was() {
    let world = World::new();
    let json5 = "{\n  agents: { defaults: { model: { primary: \"x/y\" } } },\n}\n";
    world.plant(CONFIG, json5);
    let (_, said) = world.run("install");
    assert_eq!(world.read(CONFIG), json5, "{said}");
    assert!(said.contains("openclaw.json"), "{said}");
}

#[test]
fn the_rules_are_council_s_block_in_the_workspace_agents_md() {
    let world = World::new();
    world.plant(".openclaw/workspace/AGENTS.md", "# my workspace\n");
    world.ok("install");
    let rules = world.read(".openclaw/workspace/AGENTS.md");
    assert!(rules.starts_with("# my workspace\n"), "{rules}");
    assert!(
        rules.contains("AI Council is connected to OpenClaw"),
        "{rules}"
    );
}

#[test]
fn the_uninstall_takes_council_s_package_out_and_leaves_the_person_s() {
    let world = World::new();
    world.plant(".openclaw/workspace/AGENTS.md", "# my workspace\n");
    world.ok("install");
    world.plant(&format!("{DIR}/notes.txt"), "mine\n");
    world.ok("uninstall");
    for file in [
        "index.js",
        "package.json",
        "openclaw.plugin.json",
        "registration.json",
    ] {
        assert!(
            !world.home().join(DIR).join(file).exists(),
            "{file} left behind"
        );
    }
    assert_eq!(world.read(&format!("{DIR}/notes.txt")), "mine\n");
    assert_eq!(
        world.read(".openclaw/workspace/AGENTS.md"),
        "# my workspace\n"
    );
    let config: Value = serde_json::from_str(&world.read(CONFIG)).unwrap_or(json!({}));
    assert_eq!(config["mcp"]["servers"].get("ai-council"), None, "{config}");
}
