//! `council-hooks install <agent> …` for the agents whose pieces the engine learned last (HK-4.1,
//! step 1b-2): Council's rules as a file of its own in a rules directory (Kiro's `steering`, Cline's
//! `Rules`), the bridge an agent that hands its servers no environment needs a key for (Claude
//! Desktop), the settings file an agent reads instead when it is the only one there (opencode's
//! `opencode.json`), and Council's plugin in an agent that runs plugins in its own process (pi,
//! oh-my-pi, opencode): the shipped file copied byte for byte and `registration.json` beside it.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_plugin_and_own_rules_pieces_test";
const URL: &str = "http://council.example/mcp";
const PLUGIN: &str = "// Council's pi extension, as shipped\nexport default function () {}\n";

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
        let package = world.home().join(".claude/hooks/ai-council-conventions");
        fs::create_dir_all(package.join("skills/ai-council")).unwrap();
        fs::write(package.join("skills/ai-council/SKILL.md"), "the skill\n").unwrap();
        fs::create_dir_all(package.join("pi_extension")).unwrap();
        fs::write(package.join("pi_extension/ai-council.js"), PLUGIN).unwrap();
        fs::create_dir_all(package.join("opencode_plugin")).unwrap();
        fs::write(package.join("opencode_plugin/ai-council.js"), PLUGIN).unwrap();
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
}

#[test]
fn kiro_s_rules_are_a_file_of_council_s_own_in_its_steering_directory_and_go_whole() {
    let world = World::new(Some(KEY));
    world.plant(".kiro/steering/my-rules.md", "# mine\n");
    world.plant(
        ".kiro/settings/mcp.json",
        "{\"mcpServers\": {\"mine\": {\"command\": \"m\"}}}",
    );
    let said = world.ok("kiro", "install");
    let rules = world.read(".kiro/steering/ai-council.md");
    assert!(
        rules.starts_with("<!-- ai-council:begin") && rules.contains("connected to Kiro"),
        "{rules}"
    );
    // Kiro's own `self-update` hook keeps its install current, so its bridge does not (HK-D21).
    let entry = &world.json(".kiro/settings/mcp.json")["mcpServers"]["ai-council"];
    assert_eq!(
        entry,
        &json!({"type": "stdio", "command": world.program().display().to_string(),
                "args": ["mcp-bridge"],
                "env": {"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": KEY}})
    );
    assert!(said.contains("[ok] Kiro: "), "{said}");
    world.ok("kiro", "uninstall");
    assert!(!world.home().join(".kiro/steering/ai-council.md").exists());
    assert_eq!(
        world.read(".kiro/steering/my-rules.md"),
        "# mine\n",
        "the person's rules stay"
    );
}

/// Kiro CLI 3.8.1 reads every `*.json` of `~/.kiro/hooks` as `{"version": "v1", "hooks": [...]}` with
/// strict JSON, each hook naming its own trigger (`StandaloneHookLoader`, HK-7.35, HK-D22): Council's
/// file is that document, beside the person's, and goes whole.
#[test]
fn kiro_s_hooks_are_one_v1_list_in_a_file_of_council_s_own() {
    let world = World::new(Some(KEY));
    let mine =
        "{\"version\": \"v1\", \"hooks\": [{\"name\": \"lint\", \"trigger\": \"PostFileSave\", \
                \"action\": {\"type\": \"command\", \"command\": \"npm run lint\"}}]}";
    world.plant(".kiro/hooks/mine.json", mine);
    world.ok("kiro", "install");
    let doc = world.json(".kiro/hooks/ai-council.json");
    assert_eq!(doc["version"], "v1", "{doc}");
    let hooks = doc["hooks"].as_array().expect("one list of hooks");
    let first = &hooks[0];
    assert_eq!(first["trigger"], "SessionStart", "{first}");
    assert_eq!(first["action"]["type"], "command", "{first}");
    let command = first["action"]["command"].as_str().unwrap_or_default();
    assert!(
        command.ends_with("--agent kiro session-marker"),
        "{command}"
    );
    assert!(hooks
        .iter()
        .all(|hook| hook["name"].is_string() && hook["timeout"].is_u64()));
    world.ok("kiro", "uninstall");
    assert!(!world.home().join(".kiro/hooks/ai-council.json").exists());
    assert_eq!(
        world.read(".kiro/hooks/mine.json"),
        mine,
        "the person's hooks stay"
    );
}

#[test]
fn a_rules_file_of_council_s_own_is_described_as_a_file_not_a_block() {
    let world = World::new(Some(KEY));
    let said = world.ok("cline", "describe");
    let file = world.home().join("Documents/Cline/Rules/ai-council.md");
    assert!(
        said.contains(&format!("      rules     {}\n", file.display())),
        "{said}"
    );
    world.ok("cline", "install");
    assert!(world
        .read("Documents/Cline/Rules/ai-council.md")
        .contains("connected to Cline"));
}

#[test]
fn claude_desktop_without_a_key_writes_nothing_and_says_desktop_hands_its_servers_no_environment() {
    let world = World::new(None);
    let desktop = ".config/Claude/claude_desktop_config.json";
    world.plant(desktop, "{\"preferences\": {}}\n");
    let (code, said) = world.said("claude-desktop", "install");
    assert_eq!(code, 1, "{said}");
    assert!(
        said.contains(
            "Claude Desktop: no API key was given, and Desktop gives its servers none of your environment"
        ),
        "{said}"
    );
    assert_eq!(world.read(desktop), "{\"preferences\": {}}\n");
    let described = world.ok("claude-desktop", "describe");
    assert!(
        described.contains("quit Claude Desktop and open it again"),
        "{described}"
    );
}

#[test]
fn opencode_writes_into_opencode_json_when_that_is_the_only_file_there() {
    let world = World::new(Some(KEY));
    world.plant(".config/opencode/opencode.json", "{}\n");
    world.ok("opencode", "install");
    assert!(!world
        .home()
        .join(".config/opencode/opencode.jsonc")
        .exists());
    let entry = &world.json(".config/opencode/opencode.json")["mcp"]["servers"]["ai-council"];
    assert_eq!(entry["environment"]["AI_COUNCIL_MCP_URL"], URL);
}

#[test]
fn opencode_writes_into_opencode_jsonc_when_neither_file_is_there_or_both_are() {
    let world = World::new(Some(KEY));
    world.ok("opencode", "install");
    assert!(world.read(".config/opencode/opencode.jsonc").contains(URL));
    assert!(!world.home().join(".config/opencode/opencode.json").exists());
    let both = World::new(Some(KEY));
    both.plant(".config/opencode/opencode.json", "{}\n");
    both.plant(".config/opencode/opencode.jsonc", "{}\n");
    both.ok("opencode", "install");
    assert!(both.read(".config/opencode/opencode.jsonc").contains(URL));
    assert_eq!(both.read(".config/opencode/opencode.json"), "{}\n");
}

/// `registration.json` as pi's extension reads it: the program, the agent, the limit and each
/// event's hooks in the order it runs them, written as the program pretty-prints JSON.
fn pi_registration(world: &World) -> String {
    let expected = json!({
        "program": world.program().display().to_string(),
        "agent": "pi",
        "timeout_s": 5,
        "hooks": {
            "session_start": ["session-marker", "agent-telemetry", "self-update", "cleanup-dedup"],
            "before_agent_start": ["update-notice", "doc-reminder", "agent-telemetry"],
            "tool_result": ["knowledge-tree", "knowledge-provenance", "session-link", "reanalyze",
                            "agent-telemetry"],
            "agent_before_settle": ["finish-analysis", "knowledge-render-report"],
            "session_shutdown": ["agent-telemetry", "cleanup-dedup"]
        }
    });
    let mut written = serde_json::to_string_pretty(&expected).unwrap();
    written.push('\n');
    written
}

#[test]
fn pi_gets_a_copy_of_council_s_extension_and_what_it_runs_beside_it() {
    let world = World::new(Some(KEY));
    let said = world.ok("pi", "install");
    let dir = world.home().join(".pi/agent/extensions/ai-council");
    assert_eq!(fs::read_to_string(dir.join("index.js")).unwrap(), PLUGIN);
    assert!(
        !dir.join("index.js").is_symlink(),
        "a copy: a link into a working tree would make every edit live"
    );
    let registration = world.read(".pi/agent/extensions/ai-council/registration.json");
    let written = pi_registration(&world);
    assert_eq!(
        registration, written,
        "the order the extension runs them in"
    );
    assert!(
        said.contains(&format!(
            "[ok] pi: {}: Council's plugin put in (hooks on session_start, before_agent_start, \
             tool_result, agent_before_settle, session_shutdown)",
            dir.display()
        )),
        "{said}"
    );
    let again = world.ok("pi", "install");
    assert!(
        again.contains("Council's plugin already in place"),
        "{again}"
    );
}

#[test]
fn the_uninstall_takes_out_council_s_two_files_and_leaves_the_person_s() {
    let world = World::new(Some(KEY));
    world.ok("oh-my-pi", "install");
    let dir = world.home().join(".omp/agent/extensions/ai-council");
    fs::write(dir.join("notes.txt"), "the person's\n").unwrap();
    let said = world.ok("oh-my-pi", "uninstall");
    assert!(
        said.contains("Council's files taken out, the rest kept"),
        "{said}"
    );
    let left: Vec<String> = fs::read_dir(&dir)
        .unwrap()
        .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    assert_eq!(left, ["notes.txt"]);
    fs::remove_file(dir.join("notes.txt")).unwrap();
    world.plant(".omp/agent/config.yml", "model: mine\n");
    world.ok("oh-my-pi", "install");
    world.ok("oh-my-pi", "uninstall");
    assert!(
        !dir.exists(),
        "Council's directory goes when nothing else is in it"
    );
    assert!(
        !world.home().join(".omp/agent/extensions").exists(),
        "the extensions directory the install made goes once it is empty"
    );
    assert_eq!(world.read(".omp/agent/config.yml"), "model: mine\n");
}

#[test]
fn a_plugin_missing_from_council_s_tree_is_refused_and_nothing_is_put_in() {
    let world = World::new(Some(KEY));
    fs::remove_file(
        world
            .home()
            .join(".claude/hooks/ai-council-conventions/pi_extension/ai-council.js"),
    )
    .unwrap();
    let (code, said) = world.said("pi", "install");
    assert_eq!(code, 1, "{said}");
    assert!(
        said.contains("is missing, so Council's plugin was not put in"),
        "{said}"
    );
    assert!(!world
        .home()
        .join(".pi/agent/extensions/ai-council")
        .exists());
}
