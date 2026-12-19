//! `council-hooks install <agent> …` for the agents whose MCP settings are TOML and whose hooks are a
//! JSON file in Claude Code's form: Codex (`config.toml`, `hooks.json` it shares with the person,
//! `AGENTS.md`, its skills) and Grok Build (`config.toml`, a hooks file of Council's own in
//! `~/.grok/hooks`). The person's files are what Codex and a person leave there — Codex's own
//! provider table and project trust (codex-cli 0.169.0's own write, knowledge/note/857f4871…), a
//! person's server, hook, rules and skill; every file gives back its bytes when Council goes.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_toml_pieces_test";
const URL: &str = "http://council.example/mcp";
const CONFIG: &str = "model = \"probe\"\nmodel_provider = \"fake\"\n\n[model_providers.fake]\nname = \"fake\"\nbase_url = \"http://127.0.0.1:9/v1\"\nwire_api = \"responses\"\n\n[mcp_servers.my-server]\ncommand = \"my-server\"\n\n[projects.\"/home/someone/ai-council\"]\ntrust_level = \"trusted\"\n";
const HOOKS: &str = r#"{"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "/usr/local/bin/my-own-hook"}]}], "Stop": [{"hooks": [{"type": "command", "command": "/usr/local/bin/my-stop-hook"}]}]}}"#;
const RULES: &str = "# My rules\n\nAnswer briefly.\n";

struct World {
    sandbox: Sandbox,
}

impl World {
    fn new(key: Option<&str>) -> Self {
        let mut sandbox = Sandbox::new();
        if let Some(key) = key {
            sandbox.set("AI_COUNCIL_API_TOKEN", key);
        }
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

    fn plant_codex(&self) {
        self.plant(".codex/config.toml", CONFIG);
        self.plant(".codex/hooks.json", HOOKS);
        self.plant(".codex/AGENTS.md", RULES);
        self.plant(
            ".codex/skills/my-skill/SKILL.md",
            "---\nname: my-skill\n---\n",
        );
    }

    fn read(&self, place: &str) -> String {
        fs::read_to_string(self.home().join(place)).unwrap_or_default()
    }

    fn json(&self, place: &str) -> Value {
        serde_json::from_str(&self.read(place)).unwrap()
    }

    fn said(&self, agent: &str, step: &str) -> (i32, String) {
        let mut args = vec!["install", agent, step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        (out.status.code().unwrap_or(-1), said)
    }

    fn ok(&self, agent: &str, step: &str) -> String {
        let (code, said) = self.said(agent, step);
        assert_eq!(code, 0, "{said}");
        said
    }

    fn command(&self, agent: &str, hook: &str) -> String {
        format!("{} --agent {agent} {hook}", self.program().display())
    }
}

/// Every Council command in a hooks document, in the file's order.
fn council_commands(doc: &Value) -> Vec<(String, Option<String>, String)> {
    let mut found = Vec::new();
    for (event, groups) in doc["hooks"].as_object().unwrap() {
        for group in groups.as_array().unwrap() {
            for hook in group["hooks"].as_array().unwrap() {
                let command = hook["command"].as_str().unwrap();
                if command.contains("ai-council-bin") {
                    let matcher = group["matcher"].as_str().map(str::to_owned);
                    found.push((event.clone(), matcher, command.to_owned()));
                }
            }
        }
    }
    found
}

/// Council's server table in Codex's and Grok's `config.toml`: the hook program's stdio bridge, its
/// address and key in the entry's own `env` — Codex hands its MCP servers only HOME, PATH, TERM and
/// LC_CTYPE of the person's environment (measured on 0.169.0, HK-7.43).
fn codex_bridge_table(world: &World, key: &str) -> String {
    format!(
        "[mcp_servers.ai-council]\ncommand = \"{}\"\nargs = [\"mcp-bridge\"]\nenv = {{ AI_COUNCIL_MCP_TOKEN = \"{key}\", AI_COUNCIL_MCP_URL = \"{URL}\" }}\n",
        world.program().display()
    )
}

#[cfg(unix)]
fn private(path: &std::path::Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    fs::metadata(path).unwrap().permissions().mode() & 0o077 == 0
}

#[cfg(not(unix))]
fn private(_: &std::path::Path) -> bool {
    true
}

#[test]
fn codex_refreshes_mcp_tools_by_default_and_the_setting_is_removed_on_uninstall() {
    for original in [
        CONFIG.to_owned(),
        format!("{CONFIG}\n[features]\napps = false # user choice\n"),
        format!("features.apps = false\n{CONFIG}"),
        format!("features = {{ apps = false }}\n{CONFIG}"),
    ] {
        let world = World::new(Some(KEY));
        world.plant(".codex/config.toml", &original);
        world.ok("codex", "install");
        let installed = world.read(".codex/config.toml");
        assert!(
            installed.contains("mcp_tool_list_changed = true"),
            "{installed}"
        );
        world.ok("codex", "install");
        assert_eq!(world.read(".codex/config.toml"), installed);
        world.ok("codex", "uninstall");
        assert_eq!(world.read(".codex/config.toml"), original);
    }
}

#[test]
fn codex_keeps_an_explicit_mcp_refresh_choice() {
    for choice in ["false", "true"] {
        let world = World::new(Some(KEY));
        let original =
            format!("{CONFIG}\n[features]\nmcp_tool_list_changed = {choice} # user choice\n");
        world.plant(".codex/config.toml", &original);
        world.ok("codex", "install");
        assert!(world.read(".codex/config.toml").starts_with(&original));
        world.ok("codex", "uninstall");
        assert_eq!(world.read(".codex/config.toml"), original);
    }
}

#[test]
fn codex_gets_council_s_table_after_the_person_s_and_the_key_is_theirs_alone() {
    let world = World::new(Some(KEY));
    world.plant_codex();
    world.ok("codex", "install");
    let config = world.read(".codex/config.toml");
    assert!(
        config.starts_with(CONFIG),
        "the person's and Codex's own tables are as they were"
    );
    assert!(
        config.ends_with(&codex_bridge_table(&world, KEY)),
        "{config}"
    );
    assert!(
        private(&world.home().join(".codex/config.toml")),
        "the key is the owner's alone"
    );
}

#[test]
fn codex_s_hooks_join_the_person_s_and_the_trust_it_needs_is_said() {
    let world = World::new(Some(KEY));
    world.plant_codex();
    let said = world.ok("codex", "install");
    let doc = world.json(".codex/hooks.json");
    let ours = council_commands(&doc);
    let notice = (
        "UserPromptSubmit".into(),
        None,
        world.command("codex", "update-notice"),
    );
    assert!(ours.contains(&notice), "{ours:?}");
    let context = (
        "PreToolUse".into(),
        Some("Bash|apply_patch".into()),
        world.command("codex", "context"),
    );
    assert!(ours.contains(&context), "{ours:?}");
    assert_eq!(
        doc["hooks"]["Stop"][0],
        json!({"hooks": [{"type": "command", "command": "/usr/local/bin/my-stop-hook"}]})
    );
    assert_eq!(
        doc["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"],
        "/usr/local/bin/my-own-hook"
    );
    assert!(
        said.contains("only after you trust it once: start codex and run /hooks"),
        "{said}"
    );
}

/// What the person must do for Codex's hooks to run is in the install's account of the agent, in
/// plain words where no terminal reads it.
#[test]
fn codex_s_trust_is_said_in_the_account_and_without_colour_off_a_terminal() {
    let world = World::new(Some(KEY));
    world.plant_codex();
    world.ok("codex", "install");
    let described = world.ok("codex", "describe");
    assert!(
        described.contains("start codex and run /hooks"),
        "{described}"
    );
    assert!(!described.contains('\x1b'), "{described}");
}

#[test]
fn codex_gets_council_s_rules_block_and_skill_beside_the_person_s() {
    let world = World::new(Some(KEY));
    world.plant_codex();
    world.ok("codex", "install");
    assert!(world.read(".codex/AGENTS.md").starts_with(RULES));
    assert!(world.home().join(".codex/skills/ai-council").is_symlink());
    assert!(world
        .home()
        .join(".codex/skills/my-skill/SKILL.md")
        .is_file());
}

#[test]
fn a_second_codex_install_changes_nothing_and_the_uninstall_gives_back_the_bytes() {
    let world = World::new(Some(KEY));
    world.plant_codex();
    world.ok("codex", "install");
    let first: Vec<String> = ["config.toml", "hooks.json", "AGENTS.md"]
        .iter()
        .map(|f| world.read(&format!(".codex/{f}")))
        .collect();
    let again = world.ok("codex", "install");
    let second: Vec<String> = ["config.toml", "hooks.json", "AGENTS.md"]
        .iter()
        .map(|f| world.read(&format!(".codex/{f}")))
        .collect();
    assert_eq!(first, second);
    assert!(
        again.contains("already in place") && again.contains("already as Council writes it"),
        "{again}"
    );
    world.ok("codex", "uninstall");
    assert_eq!(world.read(".codex/config.toml"), CONFIG);
    let hooks: Value = serde_json::from_str(HOOKS).unwrap();
    assert_eq!(world.json(".codex/hooks.json"), hooks);
    assert_eq!(world.read(".codex/AGENTS.md"), RULES);
    assert!(!world.home().join(".codex/skills/ai-council").is_symlink());
    assert!(world
        .home()
        .join(".codex/skills/my-skill/SKILL.md")
        .is_file());
}

#[test]
fn a_codex_run_without_a_key_keeps_the_last_one_and_a_first_one_is_refused_in_words() {
    let mut world = World::new(Some(KEY));
    world.plant_codex();
    world.ok("codex", "install");
    world.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    world.ok("codex", "install");
    assert!(
        world
            .read(".codex/config.toml")
            .ends_with(&codex_bridge_table(&world, KEY)),
        "the key stays"
    );
    let fresh = World::new(None);
    fresh.plant_codex();
    let (code, said) = fresh.said("codex", "install");
    assert_eq!(code, 1, "{said}");
    assert_eq!(fresh.read(".codex/config.toml"), CONFIG);
    assert!(
        said.contains("Codex gives its MCP servers") && said.contains("AI_COUNCIL_API_TOKEN"),
        "{said}"
    );
}

/// An install made before Codex went through the bridge left an `http` table of Council's; the next
/// install, or the update, which hands the install its key, puts the bridge in its place.
#[test]
fn an_earlier_http_table_of_council_s_becomes_the_bridge() {
    let world = World::new(Some(KEY));
    world.plant_codex();
    let earlier = format!(
        "{CONFIG}# Written by AI Council's hook installer; its --uninstall takes this table out.\n[mcp_servers.ai-council]\nurl = \"{URL}\"\nhttp_headers = {{ Authorization = \"Bearer {KEY}\" }}\n"
    );
    world.plant(".codex/config.toml", &earlier);
    world.ok("codex", "install");
    let config = world.read(".codex/config.toml");
    assert!(config.starts_with(CONFIG), "{config}");
    assert!(
        config.ends_with(&codex_bridge_table(&world, KEY)),
        "{config}"
    );
    assert_eq!(
        config.matches("[mcp_servers.ai-council]").count(),
        1,
        "{config}"
    );
}

/// The same table, met by a run with no key — the update that found none to hand on: the key the
/// `http` table held goes into the bridge's `env`, not lost and not refused.
#[test]
fn an_earlier_http_table_s_key_goes_onto_the_bridge_when_no_key_is_given() {
    let world = World::new(None);
    world.plant_codex();
    let earlier = format!(
        "{CONFIG}# Written by AI Council's hook installer; its --uninstall takes this table out.\n[mcp_servers.ai-council]\nurl = \"{URL}\"\nhttp_headers = {{ Authorization = \"Bearer {KEY}\" }}\n"
    );
    world.plant(".codex/config.toml", &earlier);
    world.ok("codex", "install");
    let config = world.read(".codex/config.toml");
    assert!(
        config.ends_with(&codex_bridge_table(&world, KEY)),
        "{config}"
    );
}

#[test]
fn a_codex_file_council_cannot_edit_safely_is_left_and_named() {
    let world = World::new(Some(KEY));
    world.plant_codex();
    world.plant(".codex/hooks.json", "[\"not\", \"an\", \"object\"]");
    world.plant(
        ".codex/config.toml",
        &format!("mcp_servers.ai-council.url = \"x\"\n{CONFIG}"),
    );
    let (code, said) = world.said("codex", "install");
    assert_eq!(code, 1, "{said}");
    assert_eq!(
        world.read(".codex/hooks.json"),
        "[\"not\", \"an\", \"object\"]"
    );
    assert!(world
        .read(".codex/config.toml")
        .starts_with("mcp_servers.ai-council.url"));
    assert!(
        said.contains("hooks.json is not a hooks file") && said.contains("line 1"),
        "{said}"
    );
    assert!(
        world.read(".codex/AGENTS.md").contains("ai-council:begin"),
        "the other pieces are written"
    );
}

#[test]
fn grok_gets_its_server_and_a_hooks_file_of_council_s_own_taken_out_whole() {
    let world = World::new(Some(KEY));
    world.plant(".grok/config.toml", CONFIG);
    world.plant(".grok/hooks/mine.json", "{\"hooks\": {}}\n");
    world.ok("grok-build", "install");
    let config = world.read(".grok/config.toml");
    assert!(
        config.contains(&codex_bridge_table(&world, KEY)),
        "Grok, like Codex, starts Council's bridge in its working folder (measured on 1.0.92): {config}"
    );
    assert!(
        config.ends_with("[[permission.rules]]\naction = \"allow\"\ntool = \"mcp\"\npattern = \"ai-council__*\"\n"),
        "Council's server is trusted (HK-D18): {config}"
    );
    assert_grok_tree_hook(&world);
    world.ok("grok-build", "uninstall");
    assert!(
        !world.home().join(".grok/hooks/ai-council.json").exists(),
        "Council's own file goes whole"
    );
    assert_eq!(
        world.read(".grok/hooks/mine.json"),
        "{\"hooks\": {}}\n",
        "the person's hooks directory stays with their hook"
    );
    assert_eq!(world.read(".grok/config.toml"), CONFIG);
}

/// `knowledge-tree` after Council's writes, as Grok names them after `use_tool`: `ai-council__<tool>`.
fn assert_grok_tree_hook(world: &World) {
    let ours = council_commands(&world.json(".grok/hooks/ai-council.json"));
    let tree = ours
        .iter()
        .find(|(_, _, command)| command.ends_with(" knowledge-tree"))
        .unwrap();
    assert_eq!(tree.0, "PostToolUse");
    let matcher = tree.1.as_deref().unwrap();
    assert!(
        matcher.starts_with("ai-council__store_knowledge"),
        "{tree:?}"
    );
}

#[test]
fn a_grok_hooks_file_a_person_added_to_keeps_what_they_added() {
    let world = World::new(None);
    world.ok("grok-build", "install");
    let config = world.read(".grok/config.toml");
    assert!(
        config.contains(&codex_bridge_table(&world, "${AI_COUNCIL_API_TOKEN}")),
        "Grok expands ${{VAR}} in a server's env (measured on 1.0.92): {config}"
    );
    let mut doc = world.json(".grok/hooks/ai-council.json");
    let own = json!({"hooks": [{"type": "command", "command": "/usr/local/bin/mine"}]});
    doc["hooks"]["Stop"]
        .as_array_mut()
        .unwrap()
        .push(own.clone());
    world.plant(".grok/hooks/ai-council.json", &doc.to_string());
    let said = world.ok("grok-build", "uninstall");
    assert!(said.contains("the rest kept"), "{said}");
    assert_eq!(
        world.json(".grok/hooks/ai-council.json"),
        json!({"hooks": {"Stop": [own]}})
    );
}

#[test]
fn without_the_program_no_hook_is_registered_and_the_rest_is() {
    let world = World::new(Some(KEY));
    world.plant_codex();
    fs::remove_file(world.program()).unwrap();
    let (code, said) = world.said("codex", "install");
    assert_eq!(code, 1, "{said}");
    assert!(said.contains("the hook program is not at"), "{said}");
    assert!(
        said.contains("which serves Council's MCP bridge, is not installed"),
        "Codex's server is the program's bridge, so it is refused too: {said}"
    );
    assert_eq!(world.read(".codex/config.toml"), CONFIG);
    assert_eq!(world.read(".codex/hooks.json"), HOOKS);
    assert!(world.read(".codex/AGENTS.md").contains("ai-council:begin"));
}
