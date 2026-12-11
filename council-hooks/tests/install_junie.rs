//! `council-hooks install junie …`: Junie CLI 26.11.4 as it was measured (HK-7.35, part 9,
//! 2026-12-02). Junie keeps everything in one home — `JUNIE_HOME` when set, else `~/.junie` — and
//! reads all four of Council's levels from there: hooks as Claude Code's `hooks` member of
//! `config.json` (a file Junie never rewrites; its own settings are `settings.json`), the MCP server
//! in `mcp/mcp.json`, the skill in `skills/`, the rules in `AGENTS.md`. Measured with `JUNIE_HOME`
//! set: a file under `~/.junie` was not read then.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use support::{stdout, Sandbox};

const KEY: &str = "aic_junie_install_test";
const URL: &str = "http://council.example/mcp";
/// The person's config: a Stop hook of their own, in Claude Code's form, and a key Council does not know.
const CONFIG: &str = "{\n  \"mine\": true,\n  \"hooks\": {\"Stop\": [{\"hooks\": [{\"type\": \"command\", \"command\": \"./mine.sh\"}]}]}\n}\n";

struct World {
    sandbox: Sandbox,
}

impl World {
    fn new() -> Self {
        let mut sandbox = Sandbox::new();
        sandbox.set("AI_COUNCIL_API_TOKEN", KEY);
        let world = Self { sandbox };
        let skill = world
            .home()
            .join(".claude/hooks/ai-council-conventions/skills/ai-council");
        fs::create_dir_all(&skill).unwrap();
        fs::write(skill.join("SKILL.md"), "the skill\n").unwrap();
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

    fn json(&self, place: &str) -> Value {
        serde_json::from_str(&self.read(place)).unwrap_or_else(|_| panic!("{place}: not JSON"))
    }

    fn ok(&self, step: &str) -> String {
        let mut args = vec!["install", "junie", step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{said}");
        said
    }

    fn command(&self, hook: &str) -> String {
        format!("{} --agent junie {hook}", self.program().display())
    }
}

/// Whether `event` in Junie's config holds a group running `hook`, with `matcher` when given.
fn registered(
    world: &World,
    config: &Value,
    event: &str,
    matcher: Option<&str>,
    hook: &str,
) -> bool {
    config["hooks"][event]
        .as_array()
        .unwrap_or_else(|| panic!("{event}: no groups"))
        .iter()
        .any(|group| {
            matcher.is_none_or(|m| group["matcher"] == m)
                && group["hooks"][0]["command"] == world.command(hook)
        })
}

/// The hooks the installer must register, by the event they stand on and their matcher.
const REGISTERED: &[(&str, Option<&str>, &str)] = &[
        ("Stop", None, "completion-check"),
        ("PostToolUse", Some("^(Bash|Write|Edit|multi_edit)$"), "reanalyze"),
        (
            "PostToolUse",
            Some("^mcp_ai-council_(list_knowledge|get_knowledge|brief_me_on|list_conventions|ask_question|store_knowledge)$"),
            "session-link",
        ),
    ("PreToolUse", Some("^(Bash|Write|Edit|multi_edit|Read)$"), "context"),
    ("PreToolUse", Some("^(Bash|Write|Edit|multi_edit|Read)$"), "kb-gate"),
    ("PreToolUse", Some("^(Bash|Write|Edit|multi_edit)$"), "recall-trigger"),
    (
        "PostToolUse",
        Some("^mcp_ai-council_(list_knowledge|get_knowledge|brief_me_on|list_conventions|ask_question)$"),
        "kb-marker",
    ),
    ("SessionStart", None, "self-update"),
    ("SessionStart", None, "install-status"),
];

#[test]
fn junie_gets_its_hooks_beside_the_person_s() {
    let world = World::new();
    world.plant(".junie/config.json", CONFIG);
    let said = world.ok("install");
    assert!(said.contains("[ok] Junie (JetBrains): "), "{said}");
    let config = world.json(".junie/config.json");
    assert_eq!(config["mine"], true);
    assert_eq!(
        config["hooks"]["Stop"][0]["hooks"][0]["command"], "./mine.sh",
        "the person's hook stays first"
    );
    for (event, matcher, hook) in REGISTERED {
        assert!(
            registered(&world, &config, event, *matcher, hook),
            "{event}: {hook}"
        );
    }
}

/// Junie runs the hooks of one event one after another, in the order they stand in the file: the
/// context hook goes first (the gate reads its outcome), and the gate before recall, so a refused
/// place is asked about before a recollection is offered.
#[test]
fn junie_runs_context_then_the_gate_then_recall() {
    let world = World::new();
    world.ok("install");
    let config = world.json(".junie/config.json");
    let at = |hook: &str| {
        config["hooks"]["PreToolUse"]
            .as_array()
            .unwrap()
            .iter()
            .position(|group| group["hooks"][0]["command"] == world.command(hook))
            .unwrap_or_else(|| panic!("{hook} is not registered"))
    };
    assert!(at("context") < at("kb-gate"), "{config}");
    assert!(at("kb-gate") < at("recall-trigger"), "{config}");
}

#[test]
fn junie_gets_council_s_server_skill_and_rules_in_its_home() {
    let world = World::new();
    world.ok("install");
    let server = &world.json(".junie/mcp/mcp.json")["mcpServers"]["ai-council"];
    assert_eq!(server["command"], world.program().display().to_string());
    assert_eq!(server["args"][0], "mcp-bridge");
    assert_eq!(server["env"]["AI_COUNCIL_MCP_URL"], URL);
    assert!(world.home().join(".junie/skills/ai-council").exists());
    assert!(world
        .read(".junie/AGENTS.md")
        .contains("<!-- ai-council:begin"));
}

#[test]
fn every_level_follows_junie_home() {
    let mut world = World::new();
    let home = world.home().join("junie-home");
    world.sandbox.set("JUNIE_HOME", home.to_str().unwrap());
    world.ok("install");
    assert!(world
        .read("junie-home/config.json")
        .contains("--agent junie"));
    assert_eq!(
        world.json("junie-home/mcp/mcp.json")["mcpServers"]["ai-council"]["env"]
            ["AI_COUNCIL_MCP_URL"],
        URL
    );
    assert!(home.join("skills/ai-council").exists());
    assert!(world
        .read("junie-home/AGENTS.md")
        .contains("<!-- ai-council:begin"));
    assert!(
        !world.home().join(".junie").exists(),
        "nothing lands where Junie does not look"
    );
}

#[test]
fn a_second_install_changes_nothing_and_the_uninstall_gives_the_config_back() {
    let world = World::new();
    world.plant(".junie/config.json", CONFIG);
    world.ok("install");
    let first = world.read(".junie/config.json");
    world.ok("install");
    assert_eq!(world.read(".junie/config.json"), first);
    world.ok("uninstall");
    assert_eq!(
        world.json(".junie/config.json"),
        serde_json::from_str::<Value>(CONFIG).unwrap()
    );
}
