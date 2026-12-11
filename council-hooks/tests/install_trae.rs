//! `council-hooks install trae|trae-cn …`: Trae as its documentation and code describe it (HK-7.35,
//! part 7, decision HK-D23 — not checked live). Its global hooks are `~/.trae/hooks.json` (Trae CN's
//! `~/.trae-cn/hooks.json`) in Claude Code's form under `hooks`, with an optional `version: 1`; the
//! person's own hooks and every other key stay.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use support::{stdout, Sandbox};

/// The person's hooks file: the documented version and a Stop hook of their own.
/// What `reanalyze` runs after in Trae: its shell tool and its two write tools.
const REANALYZE_ON: &str = "^(RunCommand|Write|Edit)$";
const PERSON_S: &str = "{\n  \"version\": 1,\n  \"hooks\": {\"Stop\": [{\"hooks\": [{\"type\": \"command\", \"command\": \"./mine.sh\"}]}]}\n}\n";

struct World {
    sandbox: Sandbox,
}

impl World {
    fn new(home_dir: &str) -> Self {
        let sandbox = Sandbox::new();
        let world = Self { sandbox };
        let skill = world
            .home()
            .join(".claude/hooks/ai-council-conventions/skills/ai-council");
        fs::create_dir_all(&skill).unwrap();
        fs::write(skill.join("SKILL.md"), "the skill\n").unwrap();
        let program = world.program();
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        support::write_executable(&program, "#!/bin/sh\n");
        fs::create_dir_all(world.home().join(home_dir)).unwrap();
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
        fs::write(self.home().join(place), text).unwrap();
    }

    fn read(&self, place: &str) -> String {
        fs::read_to_string(self.home().join(place)).unwrap_or_default()
    }

    fn json(&self, place: &str) -> Value {
        serde_json::from_str(&self.read(place)).unwrap_or_else(|_| panic!("{place}: not JSON"))
    }

    fn ok(&self, agent: &str, step: &str) -> String {
        let out = self.sandbox.program(&["install", agent, step]);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{said}");
        said
    }

    /// The commands under `event`, in the order the groups hold them.
    fn commands(&self, place: &str, event: &str) -> Vec<String> {
        self.json(place)["hooks"][event]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_default()
            .iter()
            .flat_map(|group| group["hooks"].as_array().cloned().unwrap_or_default())
            .filter_map(|hook| hook["command"].as_str().map(str::to_owned))
            .collect()
    }
}

#[test]
fn trae_s_hooks_join_the_person_s_in_hooks_json_and_the_version_stays() {
    let world = World::new(".trae");
    world.plant(".trae/hooks.json", PERSON_S);
    world.ok("trae", "install");
    let program = world.program().display().to_string();
    let stop = world.commands(".trae/hooks.json", "Stop");
    assert_eq!(
        stop[0], "./mine.sh",
        "the person's hook stays first: {stop:?}"
    );
    assert!(
        stop.contains(&format!("{program} --agent trae completion-check")),
        "{stop:?}"
    );
    let prompt = world.commands(".trae/hooks.json", "UserPromptSubmit");
    assert!(
        prompt.contains(&format!("{program} --agent trae update-notice")),
        "{prompt:?}"
    );
    assert_eq!(world.json(".trae/hooks.json")["version"], 1);
    let after = world.json(".trae/hooks.json")["hooks"]["PostToolUse"].clone();
    let matchers: Vec<&str> = after
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|group| group["matcher"].as_str())
        .collect();
    assert!(matchers.contains(&REANALYZE_ON), "{matchers:?}");
    assert!(world.json(".trae/hooks.json")["hooks"]
        .get("SessionEnd")
        .is_none());
}

#[test]
fn a_second_trae_install_changes_nothing_and_the_uninstall_gives_back_the_bytes() {
    let world = World::new(".trae");
    world.plant(".trae/hooks.json", PERSON_S);
    world.ok("trae", "install");
    let first = world.read(".trae/hooks.json");
    world.ok("trae", "install");
    assert_eq!(world.read(".trae/hooks.json"), first);
    world.ok("trae", "uninstall");
    assert_eq!(
        world.json(".trae/hooks.json"),
        serde_json::from_str::<Value>(PERSON_S).unwrap()
    );
}

#[test]
fn trae_cn_gets_its_hooks_in_its_own_home() {
    let world = World::new(".trae-cn");
    world.ok("trae-cn", "install");
    let program = world.program().display().to_string();
    assert!(world
        .commands(".trae-cn/hooks.json", "SessionStart")
        .contains(&format!("{program} --agent trae-cn self-update")));
    assert!(!world.home().join(".trae/hooks.json").exists());
}
