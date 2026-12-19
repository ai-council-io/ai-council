//! `council-hooks install <agent> install|describe|uninstall`: Council's MCP entry, skill link and
//! rules block in an agent the registry describes, each Council's own and taken out alone. The
//! person's settings are the files the agents write themselves — Zed's first `settings.json`
//! (`tests/unit/test_hooks/agent_configs/zed_initial_user_settings.json`) — and every file is read
//! back the way the agent reads it.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Output;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_pieces_test";
const URL: &str = "http://council.example/mcp";
const BEGIN: &str = "<!-- ai-council:begin (written by AI Council's hook installer; its --uninstall takes this block out) -->";
const END: &str = "<!-- ai-council:end -->";

struct World {
    sandbox: Sandbox,
}

impl World {
    fn new() -> Self {
        let mut sandbox = Sandbox::new();
        let outcomes = sandbox.path().join("outcomes.tsv");
        sandbox.set("AC_LEVEL_OUTCOMES", &outcomes.display().to_string());
        sandbox.set("AI_COUNCIL_API_TOKEN", KEY);
        let world = Self { sandbox };
        let skill = world
            .root()
            .join("ai-council-conventions/skills/ai-council");
        fs::create_dir_all(&skill).unwrap();
        fs::write(skill.join("SKILL.md"), "the skill\n").unwrap();
        // Kilo Code's hooks are Council's plugin from the package, as the shipped one carries it.
        let kilo = world.root().join("ai-council-conventions/kilo_plugin");
        fs::create_dir_all(&kilo).unwrap();
        fs::write(kilo.join("ai-council.js"), "// Council's Kilo plugin\n").unwrap();
        world
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
    }

    fn root(&self) -> PathBuf {
        self.home().join(".claude/hooks")
    }

    fn program(&self) -> PathBuf {
        self.root().join("ai-council-bin/council-hooks")
    }

    fn put_program(&self) {
        fs::create_dir_all(self.program().parent().unwrap()).unwrap();
        support::write_executable(&self.program(), "#!/bin/sh\n");
    }

    fn plant(&self, place: &str, text: &str) -> PathBuf {
        let path = self.home().join(place);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, text).unwrap();
        path
    }

    fn run(&self, agent: &str, step: &str) -> Output {
        let mut args = vec!["install", agent, step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        self.sandbox.program(&args)
    }

    /// The step's output, stdout and stderr together, and its exit code.
    fn said(&self, agent: &str, step: &str) -> (i32, String) {
        let out = self.run(agent, step);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        (out.status.code().unwrap_or(-1), said)
    }

    fn ok(&self, agent: &str, step: &str) -> String {
        let (code, said) = self.said(agent, step);
        assert_eq!(code, 0, "{said}");
        said
    }

    fn outcomes(&self) -> String {
        fs::read_to_string(self.sandbox.var("AC_LEVEL_OUTCOMES")).unwrap_or_default()
    }

    fn without_key(&mut self) {
        self.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    }
}

fn zed_settings() -> String {
    let file = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../tests/unit/test_hooks/agent_configs/zed_initial_user_settings.json");
    fs::read_to_string(file).unwrap()
}

/// A JSON file with comments and trailing commas, read as the agent reads it: through the jsonc of
/// the Python installer's tests — here, the comments and commas stripped by hand for serde.
fn jsonc(path: &Path) -> Value {
    let text = fs::read_to_string(path).unwrap();
    let mut plain = String::new();
    for line in text.lines() {
        let line = match line.find("//") {
            Some(at) if !line[..at].contains('"') || line[..at].matches('"').count() % 2 == 0 => {
                &line[..at]
            }
            _ => line,
        };
        plain.push_str(line);
        plain.push('\n');
    }
    let plain = regex::Regex::new(r",(\s*[}\]])")
        .unwrap()
        .replace_all(&plain, "$1");
    serde_json::from_str(&plain).unwrap_or_else(|error| panic!("{error}: {plain}"))
}

#[cfg(unix)]
fn set_mode(path: &Path, mode: u32) {
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(path, fs::Permissions::from_mode(mode)).unwrap();
}

#[cfg(unix)]
fn mode_of(path: &Path) -> u32 {
    use std::os::unix::fs::PermissionsExt;
    fs::metadata(path).unwrap().permissions().mode() & 0o777
}

const ZED_FILE: &str = ".config/zed/settings.json";
const KILO_FILE: &str = ".config/kilo/kilo.jsonc";
const VSCODE_FILE: &str = ".config/Code/User/mcp.json";

/// Zed's settings as the person left them, with an empty `context_servers` — what is left once
/// Council's entry is taken out of what the install wrote.
/// The person's settings as they were: `context_servers`, which Council made, goes with its entry.
/// The bridge entry of an agent Council puts no hooks into: the bridge checks the install at its start.
fn bridge_keeping_the_install_current(world: &World) -> Value {
    json!({"command": world.program().display().to_string(), "args": ["mcp-bridge", "--self-update"],
           "env": {"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": KEY}})
}

fn zed_settings_with_no_server(world: &World) -> Value {
    jsonc(&world.plant("before.json", &zed_settings()))
}

#[cfg(unix)]
#[test]
fn zed_s_settings_get_council_s_server_and_keep_their_comments_and_commas() {
    let world = World::new();
    world.put_program();
    let file = world.plant(ZED_FILE, &zed_settings());
    let said = world.ok("zed", "install");
    let after = fs::read_to_string(&file).unwrap();
    let mut doc = jsonc(&file);
    let servers = doc["context_servers"].as_object_mut().unwrap();
    // Zed's agent has no hooks: its bridge is what keeps the install current (HK-D21).
    assert_eq!(
        servers.remove("ai-council"),
        Some(bridge_keeping_the_install_current(&world))
    );
    assert!(servers.is_empty(), "Council's server was the only one");
    doc.as_object_mut().unwrap().shift_remove("context_servers");
    assert_eq!(
        doc,
        zed_settings_with_no_server(&world),
        "the person's settings read as before"
    );
    let header = zed_settings().split('{').next().unwrap().to_owned();
    assert!(
        after.starts_with(&header) && after.contains("\"dark\": \"One Dark\",\n"),
        "{after}"
    );
    assert_eq!(mode_of(&file) & 0o077, 0, "the file holds the key");
    let line = format!(
        "[ok] Zed: {}: the ai-council server written",
        file.display()
    );
    assert!(said.contains(&line), "{said}");
}

#[cfg(unix)]
#[test]
fn zed_gets_the_skill_link_and_the_rules_block_and_each_level_is_reported() {
    let world = World::new();
    world.put_program();
    world.ok("zed", "install");
    let link = world.home().join(".agents/skills/ai-council");
    let skill = world
        .root()
        .join("ai-council-conventions/skills/ai-council");
    assert_eq!(fs::read_link(&link).unwrap(), skill);
    let rules = fs::read_to_string(world.home().join(".config/zed/AGENTS.md")).unwrap();
    let closed = rules.ends_with(&format!("{END}\n"));
    assert!(
        rules.starts_with(BEGIN) && rules.contains("connected to Zed") && closed,
        "{rules}"
    );
    let outcomes = world.outcomes();
    for level in ["mcp", "skill", "rules"] {
        let line = format!("zed\t{level}\tok\t");
        assert!(outcomes.contains(&line), "{outcomes}");
    }
}

#[cfg(unix)]
#[test]
fn a_second_install_changes_nothing_and_the_uninstall_gives_back_the_person_s_files() {
    let world = World::new();
    world.put_program();
    let file = world.plant(ZED_FILE, &zed_settings());
    let rules = world.plant(".config/zed/AGENTS.md", "# my own rules\n");
    world.ok("zed", "install");
    let (first, first_rules) = (fs::read(&file).unwrap(), fs::read(&rules).unwrap());
    let again = world.ok("zed", "install");
    assert_eq!(fs::read(&file).unwrap(), first);
    assert_eq!(fs::read(&rules).unwrap(), first_rules);
    assert!(again.contains("already as Council writes it"), "{again}");
    world.ok("zed", "uninstall");
    assert_eq!(jsonc(&file), zed_settings_with_no_server(&world));
    assert_eq!(fs::read_to_string(&rules).unwrap(), "# my own rules\n");
    assert!(!world.home().join(".agents/skills/ai-council").is_symlink());
}

#[cfg(unix)]
#[test]
fn a_rules_file_that_was_council_s_alone_goes_with_the_uninstall() {
    let world = World::new();
    world.put_program();
    world.ok("zed", "install");
    let rules = world.home().join(".config/zed/AGENTS.md");
    assert!(rules.is_file(), "control: Council wrote it");
    world.ok("zed", "uninstall");
    assert!(!rules.exists());
}

#[cfg(unix)]
#[test]
fn zed_without_a_key_gets_no_server_and_it_is_said() {
    let mut world = World::new();
    world.put_program();
    world.without_key();
    let file = world.plant(ZED_FILE, &zed_settings());
    let (code, said) = world.said("zed", "install");
    assert_eq!(code, 1, "{said}");
    assert_eq!(fs::read_to_string(&file).unwrap(), zed_settings());
    assert!(said.contains("[warn] Zed: no API key was given"), "{said}");
    let outcomes = world.outcomes();
    assert!(outcomes.contains("zed\tmcp\trefused\t"), "{outcomes}");
    assert!(
        outcomes.contains("zed\tskill\tok\t"),
        "the other pieces run all the same: {outcomes}"
    );
}

#[cfg(unix)]
#[test]
fn a_kilo_config_with_comments_keeps_them_and_gets_council_s_server() {
    let world = World::new();
    world.put_program();
    let text = "{\n  // my servers\n  \"mcp\": {\n    \"mine\": {\"type\": \"local\", \"command\": [\"x\"]},\n  },\n}\n";
    let file = world.plant(KILO_FILE, text);
    world.ok("kilo-code", "install");
    let after = fs::read_to_string(&file).unwrap();
    assert!(
        after.contains("// my servers")
            && after.contains("\"mine\": {\"type\": \"local\", \"command\": [\"x\"]},"),
        "{after}"
    );
    assert_eq!(
        jsonc(&file)["mcp"]["ai-council"]["environment"]["AI_COUNCIL_MCP_URL"],
        URL,
        "the bridge (HK-7.43)"
    );
    world.ok("kilo-code", "uninstall");
    assert_eq!(
        fs::read_to_string(&file).unwrap(),
        text,
        "the uninstall gives back the bytes"
    );
}

#[cfg(unix)]
#[test]
fn a_kilo_config_it_cannot_read_is_left_and_named() {
    let world = World::new();
    let text = "{ \"mcp\": { not json\n";
    let file = world.plant(KILO_FILE, text);
    let (code, said) = world.said("kilo-code", "install");
    assert_eq!(code, 1, "{said}");
    assert_eq!(fs::read_to_string(&file).unwrap(), text);
    assert!(
        said.contains(&file.display().to_string()) && said.contains("not changed"),
        "{said}"
    );
}

#[cfg(unix)]
#[test]
fn vscode_gets_the_program_s_bridge_and_its_plain_file_keeps_the_person_s_servers() {
    let world = World::new();
    world.put_program();
    let file = world.plant(
        VSCODE_FILE,
        "{\n  \"servers\": {\n    \"mine\": {\"type\": \"http\", \"url\": \"http://x\"}\n  },\n  \"inputs\": []\n}\n",
    );
    set_mode(&file, 0o644);
    let said = world.ok("copilot-vscode", "install");
    let doc: Value = serde_json::from_str(&fs::read_to_string(&file).unwrap()).unwrap();
    assert_eq!(
        doc["servers"]["ai-council"],
        json!({"type": "stdio", "command": world.program().display().to_string(),
               "args": ["mcp-bridge", "--self-update"],
               "env": {"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": KEY}})
    );
    assert_eq!(doc["servers"]["mine"]["url"], "http://x");
    assert_eq!(doc["inputs"], json!([]));
    assert_eq!(mode_of(&file), 0o600, "the file holds the key now");
    assert!(said.contains("[ok] GitHub Copilot in VS Code: "), "{said}");
    world.ok("copilot-vscode", "uninstall");
    let doc: Value = serde_json::from_str(&fs::read_to_string(&file).unwrap()).unwrap();
    assert_eq!(
        doc,
        json!({"servers": {"mine": {"type": "http", "url": "http://x"}}, "inputs": []})
    );
}

#[cfg(unix)]
#[test]
fn vscode_without_the_program_gets_no_bridge_and_it_is_said() {
    let world = World::new();
    let (code, said) = world.said("copilot-vscode", "install");
    assert_eq!(code, 1, "{said}");
    assert!(
        said.contains("the hook program, which serves Council's MCP bridge, is not installed at"),
        "{said}"
    );
    assert!(!world.home().join(VSCODE_FILE).exists());
}

#[cfg(unix)]
#[test]
fn a_skill_of_the_same_name_that_is_not_council_s_is_left_as_it_is() {
    let world = World::new();
    let theirs = world.plant(".config/kilo/skills/ai-council/SKILL.md", "theirs\n");
    let (code, said) = world.said("kilo-code", "install");
    assert_eq!(code, 1, "{said}");
    assert_eq!(fs::read_to_string(&theirs).unwrap(), "theirs\n");
    assert!(
        said.contains("a skill of the same name that is not Council's"),
        "{said}"
    );
}

#[cfg(unix)]
#[test]
fn every_skill_in_council_s_tree_is_linked_described_and_taken_out() {
    let world = World::new();
    world.put_program();
    let extra = world
        .root()
        .join("ai-council-conventions/skills/another-skill");
    fs::create_dir_all(&extra).unwrap();
    fs::write(extra.join("SKILL.md"), "another skill of Council's\n").unwrap();
    let person = world.plant(".config/kilo/skills/my-skill/SKILL.md", "mine\n");

    let said = world.ok("kilo-code", "install");
    let place = world.home().join(".config/kilo/skills");
    assert_eq!(
        fs::read_link(place.join("ai-council")).unwrap(),
        world
            .root()
            .join("ai-council-conventions/skills/ai-council")
    );
    assert_eq!(fs::read_link(place.join("another-skill")).unwrap(), extra);
    assert!(said.contains("the skill linked"), "{said}");

    let described = world.ok("kilo-code", "describe");
    assert!(
        described.contains(&format!(
            "      skill     {}",
            place.join("another-skill").display()
        )),
        "{described}"
    );

    world.ok("kilo-code", "uninstall");
    assert!(!place.join("ai-council").is_symlink());
    assert!(!place.join("another-skill").is_symlink());
    assert_eq!(fs::read_to_string(&person).unwrap(), "mine\n");
}

#[cfg(unix)]
#[test]
fn the_uninstall_takes_out_only_a_link_into_council_s_tree() {
    let world = World::new();
    world.put_program();
    let link = world.home().join(".config/kilo/skills/ai-council");
    fs::create_dir_all(link.parent().unwrap()).unwrap();
    std::os::unix::fs::symlink(world.home().join("elsewhere"), &link).unwrap();
    world.ok("kilo-code", "uninstall");
    assert!(link.is_symlink(), "a link a person made stays");
    fs::remove_file(&link).unwrap();
    world.ok("kilo-code", "install");
    assert!(link.is_symlink(), "control: Council's own link is made");
    world.ok("kilo-code", "uninstall");
    assert!(!link.is_symlink(), "and taken out");
}

#[cfg(unix)]
#[test]
fn a_rules_file_with_a_begin_line_and_no_end_is_left_and_named() {
    let world = World::new();
    let text = format!("mine\n{BEGIN}\nhalf\n");
    let rules = world.plant(".config/zed/AGENTS.md", &text);
    let (code, said) = world.said("zed", "install");
    assert_eq!(code, 1, "{said}");
    assert_eq!(fs::read_to_string(&rules).unwrap(), text);
    assert!(said.contains("no end line after it"), "{said}");
}

#[test]
fn describe_names_each_place_the_target_writes() {
    let world = World::new();
    let said = world.ok("zed", "describe");
    let home = world.home();
    for line in [
        format!(
            "      MCP       {} (context_servers.ai-council, through the hook program's MCP bridge)",
            home.join(ZED_FILE).display()
        ),
        format!(
            "      skill     {}",
            home.join(".agents/skills/ai-council").display()
        ),
        format!(
            "      rules     {} (the AI Council block)",
            home.join(".config/zed/AGENTS.md").display()
        ),
    ] {
        assert!(said.contains(&line), "{line}\n{said}");
    }
    let vscode = world.ok("copilot-vscode", "describe");
    assert!(
        vscode.contains("through the hook program's MCP bridge")
            && vscode.contains("asks you to trust a new server once"),
        "{vscode}"
    );
}

#[test]
fn an_agent_this_step_does_not_install_is_refused_before_a_write() {
    let world = World::new();
    // Claude Code's target is code of its own.
    for agent in ["no-such-agent", "claude-code"] {
        let (code, said) = world.said(agent, "install");
        assert_eq!(code, 2, "{agent}: {said}");
    }
    assert!(!world.home().join(".claude/settings.json").exists());
    let (code, said) = world.said("zed", "reinstall");
    assert_eq!(code, 2, "{said}");
}
