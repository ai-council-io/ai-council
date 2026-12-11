//! `council-hooks install goose …`: Goose 1.61.1 as it was measured (HK-7.35, part 6, 2026-12-02).
//! Goose runs hooks only from plugins — every directory under `~/.agents/plugins` is one, its hooks
//! the `hooks/hooks.json` in it, in Claude Code's form; no `plugin.json` is needed. Council's hooks
//! are therefore a plugin of Council's own, `~/.agents/plugins/ai-council`, and taking them out takes
//! the plugin's directory with them: an empty directory there is still a plugin Goose lists.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use support::{stdout, Sandbox};

const KEY: &str = "aic_goose_install_test";
const URL: &str = "http://council.example/mcp";
const HOOKS: &str = ".agents/plugins/ai-council/hooks/hooks.json";
/// A plugin of the person's own beside Council's.
const PERSON_S_PLUGIN: &str = ".agents/plugins/mine/hooks/hooks.json";
const PERSON_S_HOOKS: &str = "{\"hooks\": {\"Stop\": [{\"hooks\": [{\"type\": \"command\", \"command\": \"./mine.sh\"}]}]}}\n";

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
        fs::create_dir_all(world.home().join(".config/goose")).unwrap();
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

    fn exists(&self, place: &str) -> bool {
        self.home().join(place).exists()
    }

    fn ok(&self, step: &str) -> String {
        let mut args = vec!["install", "goose", step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{said}");
        said
    }
}

/// The commands `event` runs in Council's plugin, with each group's matcher.
fn commands(hooks: &Value, event: &str) -> Vec<(String, String)> {
    hooks["hooks"][event]
        .as_array()
        .unwrap_or_else(|| panic!("{event}: no groups"))
        .iter()
        .map(|group| {
            let matcher = group["matcher"].as_str().unwrap_or_default().to_owned();
            let command = group["hooks"][0]["command"].as_str().unwrap().to_owned();
            (matcher, command)
        })
        .collect()
}

#[test]
fn goose_gets_council_s_hooks_as_a_plugin_of_its_own() {
    let world = World::new();
    world.plant(PERSON_S_PLUGIN, PERSON_S_HOOKS);
    let said = world.ok("install");
    assert!(said.contains("[ok] Goose: "), "{said}");
    let hooks: Value = serde_json::from_str(&world.read(HOOKS)).expect("Council's plugin");
    let program = world.program().display().to_string();
    let run = |hook: &str| format!("{program} --agent goose {hook}");
    assert!(commands(&hooks, "Stop").contains(&(String::new(), run("completion-check"))));
    assert!(commands(&hooks, "SessionStart").contains(&(String::new(), run("self-update"))));
    assert!(commands(&hooks, "SessionStart").contains(&(String::new(), run("update-notice"))));
    assert!(commands(&hooks, "PostToolUse")
        .contains(&("^(shell|write|edit)$".to_owned(), run("reanalyze"))));
    assert_eq!(
        world.read(PERSON_S_PLUGIN),
        PERSON_S_HOOKS,
        "the person's plugin is not touched"
    );
}

#[test]
fn a_second_install_changes_nothing() {
    let world = World::new();
    world.ok("install");
    let first = world.read(HOOKS);
    world.ok("install");
    assert_eq!(world.read(HOOKS), first);
}

#[test]
fn the_uninstall_takes_council_s_plugin_out_whole_and_leaves_the_person_s() {
    let world = World::new();
    world.plant(PERSON_S_PLUGIN, PERSON_S_HOOKS);
    world.ok("install");
    world.ok("uninstall");
    assert!(
        !world.exists(".agents/plugins/ai-council"),
        "an empty plugin directory is still a plugin to Goose"
    );
    assert_eq!(world.read(PERSON_S_PLUGIN), PERSON_S_HOOKS);
    assert!(world.exists(".agents/plugins"), "the plugins' place stays");
}
