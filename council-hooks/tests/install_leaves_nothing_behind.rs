//! An install followed by its uninstall gives the person back the home they had: every file of
//! theirs byte for byte, and nothing of Council's — no settings file Council made that now holds
//! nothing (`{}`), no directory Council made that is now empty (defect 5a6f4911: Devin's
//! `mcp_config.json` and `skills`, Kiro's `skills` and `steering`, CodeBuddy's `.mcp.json`, which
//! hid the person's own servers in `mcp.json` from CodeBuddy once it was there).
//!
//! The comparison skips only Council's hooks root (`~/.claude/hooks`), which holds the program the
//! pieces run and is not a piece's to take out.

mod support;

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use support::{stdout, Sandbox};

const KEY: &str = "aic_leaves_nothing_test";
const URL: &str = "http://council.example/mcp";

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
        let program = world
            .home()
            .join(".claude/hooks/ai-council-bin/council-hooks");
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        support::write_executable(&program, "#!/bin/sh\n");
        world
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
    }

    fn plant(&self, place: &str, text: &str) {
        let path = self.home().join(place);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    fn dir(&self, place: &str) {
        fs::create_dir_all(self.home().join(place)).unwrap();
    }

    fn step(&self, agent: &str, step: &str) -> String {
        let mut args = vec!["install", agent, step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{agent} {step}: {said}");
        said
    }

    /// Every path under HOME outside Council's hooks root: a file with its bytes, a directory as
    /// `None`.
    fn snapshot(&self) -> BTreeMap<String, Option<Vec<u8>>> {
        let mut found = BTreeMap::new();
        walk(&self.home(), &self.home(), &mut found);
        found
    }

    /// Install `agent`, check that it wrote something, uninstall it, and require the home it had.
    fn round_trip(&self, agent: &str) -> String {
        let before = self.snapshot();
        self.step(agent, "install");
        assert_ne!(
            self.snapshot(),
            before,
            "{agent}: the install wrote nothing"
        );
        let said = self.step(agent, "uninstall");
        assert_eq!(self.snapshot(), before, "{agent}: {said}");
        said
    }
}

fn walk(root: &Path, at: &Path, found: &mut BTreeMap<String, Option<Vec<u8>>>) {
    let Ok(entries) = fs::read_dir(at) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let name = path.strip_prefix(root).unwrap().display().to_string();
        if name == ".claude/hooks" {
            continue;
        }
        let meta = fs::symlink_metadata(&path).unwrap();
        if meta.is_dir() {
            found.insert(format!("{name}/"), None);
            walk(root, &path, found);
        } else {
            found.insert(name, Some(fs::read(&path).unwrap_or_default()));
        }
    }
}

#[test]
fn devin_gets_back_the_one_settings_file_it_had() {
    let world = World::new();
    world.plant(".config/devin/config.json", "{\n  \"model\": \"mine\"\n}\n");
    world.round_trip("devin");
}

#[test]
fn kiro_gets_back_its_own_hook_and_no_directory_council_made() {
    let world = World::new();
    world.plant(
        ".kiro/hooks/mine.json",
        "{\"version\": \"v1\", \"hooks\": []}\n",
    );
    world.round_trip("kiro");
}

#[test]
fn codebuddy_s_person_s_servers_stay_the_ones_it_reads() {
    let world = World::new();
    world.plant(".codebuddy/models.json", "{\"models\": []}\n");
    world.round_trip("codebuddy");
    assert!(!world.home().join(".codebuddy/.mcp.json").exists());

    let with_servers = World::new();
    with_servers.plant(
        ".codebuddy/mcp.json",
        "{\n  \"mcpServers\": {\n    \"mine\": {\n      \"command\": \"m\"\n    }\n  }\n}\n",
    );
    with_servers.round_trip("codebuddy");
}

#[test]
fn an_agent_council_made_the_whole_home_of_is_taken_out_whole() {
    let world = World::new();
    world.round_trip("kiro");
    assert!(!world.home().join(".kiro").exists());
}

#[test]
fn a_directory_of_the_person_s_home_is_never_taken_even_when_council_emptied_it() {
    let world = World::new();
    world.dir("Documents");
    world.round_trip("cline");
    assert!(
        world.home().join("Documents").is_dir(),
        "~/Documents is the person's, empty or not"
    );
    assert!(!world.home().join(".cline").exists(), "Cline's own tree");

    let zed = World::new();
    zed.plant(
        ".config/zed/settings.json",
        "{\n  \"theme\": \"One Dark\"\n}\n",
    );
    zed.dir(".agents");
    zed.round_trip("zed");
    assert!(zed.home().join(".agents").is_dir(), "~/.agents is shared");
}

#[test]
fn a_file_with_a_comment_of_the_person_s_is_kept_though_it_holds_no_member() {
    let world = World::new();
    world.plant(".config/zed/settings.json", "// mine\n{}\n");
    world.dir(".agents");
    world.round_trip("zed");
}

#[test]
fn an_uninstall_with_nothing_of_council_s_there_takes_no_empty_directory() {
    let world = World::new();
    world.dir(".kiro/skills");
    world.dir(".kiro/settings");
    world.dir(".config/devin/skills");
    let before = world.snapshot();
    world.step("kiro", "uninstall");
    world.step("devin", "uninstall");
    assert_eq!(world.snapshot(), before);
}
