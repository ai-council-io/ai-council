//! `council-hooks install codebuddy …`: CodeBuddy Code 2.188.1 as it was measured (HK-7.35, part 5,
//! 2026-12-02). Its hooks are Claude Code's `hooks` member of `settings.json`, under
//! `CODEBUDDY_CONFIG_DIR` when that is set; its user MCP servers are read from ONE file — the first
//! of `.mcp.json`, `mcp.json` (both in its configuration directory) and `~/.codebuddy.json` that
//! exists (measured: with all three there, only `.mcp.json`'s servers were offered to the model), so
//! Council's server goes into that file and a new `.mcp.json` would hide the person's servers; its
//! rules are a block of Council's in `CODEBUDDY.md`.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_codebuddy_install_test";
const URL: &str = "http://council.example/mcp";
/// The person's settings: a model choice and a Stop hook of their own, in Claude Code's form.
const SETTINGS: &str = "{\n  \"model\": \"smoke\",\n  \"hooks\": {\"Stop\": [{\"hooks\": [{\"type\": \"command\", \"command\": \"./mine.sh\"}]}]}\n}\n";
const PERSON_S_SERVER: &str = "{\"mcpServers\": {\"mine\": {\"command\": \"m\"}}}\n";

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

    fn exists(&self, place: &str) -> bool {
        self.home().join(place).exists()
    }

    fn ok(&self, step: &str) -> String {
        let mut args = vec!["install", "codebuddy", step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{said}");
        said
    }

    fn command(&self, hook: &str) -> String {
        format!("{} --agent codebuddy {hook}", self.program().display())
    }
}

/// Council's server: the hook program's bridge, which CodeBuddy 2.188.1 starts in its working folder,
/// so each call names the tree it works in (HK-7.43, batch 3c).
fn council_s_server(world: &World) -> Value {
    json!({"type": "stdio", "command": world.program().display().to_string(), "args": ["mcp-bridge"],
           "env": {"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": KEY}})
}

/// Whether `event` in CodeBuddy's settings holds a group running `hook`, with `matcher` when given.
fn registered(
    world: &World,
    settings: &Value,
    event: &str,
    matcher: Option<&str>,
    hook: &str,
) -> bool {
    settings["hooks"][event]
        .as_array()
        .unwrap_or_else(|| panic!("{event}: no groups"))
        .iter()
        .any(|group| {
            matcher.is_none_or(|m| group["matcher"] == m)
                && group["hooks"][0]["command"] == world.command(hook)
        })
}

#[test]
fn codebuddy_gets_its_hooks_beside_the_person_s() {
    let world = World::new();
    world.plant(".codebuddy/settings.json", SETTINGS);
    let said = world.ok("install");
    assert!(said.contains("[ok] CodeBuddy Code: "), "{said}");
    let settings = world.json(".codebuddy/settings.json");
    assert_eq!(settings["model"], "smoke");
    assert_eq!(
        settings["hooks"]["Stop"][0]["hooks"][0]["command"], "./mine.sh",
        "the person's hook stays first"
    );
    for (event, matcher, hook) in [
        ("Stop", None, "completion-check"),
        ("PostToolUse", Some("^(Bash|Write|Edit)$"), "reanalyze"),
        ("SessionStart", None, "self-update"),
    ] {
        assert!(
            registered(&world, &settings, event, matcher, hook),
            "{event}: {hook}"
        );
    }
}

/// The hooks Council runs before a call, in the order CodeBuddy's settings hold them.
fn before_a_call(world: &World, settings: &Value) -> Vec<String> {
    let groups = settings["hooks"]["PreToolUse"].as_array().cloned();
    groups
        .unwrap_or_default()
        .iter()
        .filter_map(|group| group["hooks"][0]["command"].as_str().map(str::to_owned))
        .filter_map(|command| {
            let prefix = world.command("");
            command.strip_prefix(&prefix).map(str::to_owned)
        })
        .collect()
}

/// The KB-first gate, a file's knowledge, recall and the hand-over read CodeBuddy's own session record
/// (HK-7.39). CodeBuddy runs the hooks of a call at once and hands its model only the refusal of the
/// hook registered LAST (measured on 2.188.1), so the hand-over — a debt its witness settles — is last.
#[test]
fn codebuddy_hands_over_last_of_the_hooks_that_refuse_a_call() {
    let world = World::new();
    world.ok("install");
    let settings = world.json(".codebuddy/settings.json");
    assert_eq!(
        before_a_call(&world, &settings),
        ["context", "kb-gate", "recall-trigger", "deliver-to-agent"]
    );
    let council = "^mcp__ai-council__(list_knowledge|get_knowledge|brief_me_on|list_conventions|ask_question)$";
    for (event, matcher, hook) in [
        ("PreToolUse", Some("^(Bash|Read|Write|Edit)$"), "kb-gate"),
        ("PreToolUse", Some("^(Bash|Write|Edit)$"), "recall-trigger"),
        ("PostToolUse", Some(council), "kb-marker"),
        (
            "PostToolUse",
            Some("^mcp__ai-council__(get_knowledge|brief_me_on)$"),
            "knowledge-read",
        ),
    ] {
        assert!(
            registered(&world, &settings, event, matcher, hook),
            "{event}: {hook}"
        );
    }
}

#[test]
fn codebuddy_gets_council_s_server_and_rules_and_the_person_is_told_what_codebuddy_p_needs() {
    let world = World::new();
    world.ok("install");
    assert_eq!(
        world.json(".codebuddy/.mcp.json")["mcpServers"]["ai-council"],
        council_s_server(&world)
    );
    let rules = world.read(".codebuddy/CODEBUDDY.md");
    assert!(rules.contains("<!-- ai-council:begin"), "{rules}");
    let described = world.ok("describe");
    assert!(
        described.contains("DeferExecuteTool(mcp__ai-council__*)"),
        "the person is told how codebuddy -p lets Council's tools run: {described}"
    );
}

#[test]
fn council_s_server_goes_into_the_one_mcp_file_codebuddy_reads() {
    for place in [".codebuddy/mcp.json", ".codebuddy.json"] {
        let world = World::new();
        world.plant(place, PERSON_S_SERVER);
        world.ok("install");
        assert!(
            !world.exists(".codebuddy/.mcp.json"),
            "{place}: a new .mcp.json would hide it"
        );
        let doc = world.json(place);
        assert_eq!(doc["mcpServers"]["mine"]["command"], "m", "{place}");
        assert_eq!(
            doc["mcpServers"]["ai-council"],
            council_s_server(&world),
            "{place}"
        );
        world.ok("uninstall");
        assert_eq!(
            world.json(place),
            serde_json::from_str::<Value>(PERSON_S_SERVER).unwrap()
        );
    }
}

#[test]
fn a_second_install_changes_nothing_and_the_uninstall_gives_the_settings_back() {
    let world = World::new();
    world.plant(".codebuddy/settings.json", SETTINGS);
    world.ok("install");
    let first = world.read(".codebuddy/settings.json");
    world.ok("install");
    assert_eq!(world.read(".codebuddy/settings.json"), first);
    world.ok("uninstall");
    assert_eq!(
        world.json(".codebuddy/settings.json"),
        serde_json::from_str::<Value>(SETTINGS).unwrap()
    );
}

#[test]
fn the_hooks_and_the_server_follow_codebuddy_config_dir() {
    let mut world = World::new();
    let config = world.home().join("cb-config");
    world
        .sandbox
        .set("CODEBUDDY_CONFIG_DIR", config.to_str().unwrap());
    world.ok("install");
    assert!(world
        .read("cb-config/settings.json")
        .contains("--agent codebuddy"));
    assert_eq!(
        world.json("cb-config/.mcp.json")["mcpServers"]["ai-council"],
        council_s_server(&world)
    );
    assert!(!world.exists(".codebuddy/settings.json"));
}
