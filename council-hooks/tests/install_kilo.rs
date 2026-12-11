//! `council-hooks install kilo-code …` (HK-7.35 part 11): Kilo Code loads plugins from single files in
//! its plugin directory and not from a directory with `index.js` (measured on CLI 7.8.40), so Council's
//! plugin is `ai-council.js` there with `ai-council.json` beside it; the rules are a file of Council's
//! own in `~/.kilo/rules`, every `*.md` of which reaches the model; MCP goes into `kilo.jsonc`, the
//! file the CLI and the extension share. Amp loads single files from its plugins directory too
//! (HK-7.35 part 10), and its plugin is laid out the same way.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_kilo_install_test";
const URL: &str = "http://council.example/mcp";
const PLUGIN: &str =
    "// Council's Kilo plugin, as shipped\nexport const AiCouncil = async () => ({});\n";
const PLUGINS: &str = ".config/kilo/plugin";
const AMP_PLUGIN: &str = "// Council's Amp plugin, as shipped\nexport default function () {}\n";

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
        fs::create_dir_all(package.join("kilo_plugin")).unwrap();
        fs::write(package.join("kilo_plugin/ai-council.js"), PLUGIN).unwrap();
        fs::create_dir_all(package.join("amp_plugin")).unwrap();
        fs::write(package.join("amp_plugin/ai-council.js"), AMP_PLUGIN).unwrap();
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

    fn ok(&self, step: &str) -> String {
        self.ok_for("kilo-code", step)
    }

    fn ok_for(&self, agent: &str, step: &str) -> String {
        let mut args = vec!["install", agent, step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{said}");
        said
    }
}

/// What the plugin reads beside itself: the program, the agent it names, the limit and each event's
/// hooks in the order the plugin runs them, written as the program pretty-prints JSON.
fn registration(world: &World) -> String {
    let expected = json!({
        "program": world.program().display().to_string(),
        "agent": "kilo-code",
        "timeout_s": 5,
        "hooks": {
            "plugin.setup": ["self-update"],
            "session.created": ["session-marker", "agent-telemetry", "cleanup-dedup"],
            "chat.message": ["update-notice", "doc-reminder", "project-conventions", "agent-telemetry"],
            "tool.execute.after": ["knowledge-tree", "knowledge-provenance", "session-link", "reanalyze",
                                   "agent-telemetry"],
            "session.idle": ["finish-analysis", "knowledge-render-report"]
        }
    });
    let mut written = serde_json::to_string_pretty(&expected).unwrap();
    written.push('\n');
    written
}

#[test]
fn council_s_plugin_is_a_single_file_in_kilo_s_plugin_directory_with_its_registration_beside_it() {
    let world = World::new();
    world.plant(&format!("{PLUGINS}/mine.js"), "// the person's plugin\n");
    let said = world.ok("install");
    assert_eq!(world.read(&format!("{PLUGINS}/ai-council.js")), PLUGIN);
    assert_eq!(
        world.read(&format!("{PLUGINS}/ai-council.json")),
        registration(&world)
    );
    assert!(
        !world.home().join(PLUGINS).join("ai-council").exists(),
        "Kilo does not load a plugin directory"
    );
    assert!(said.contains("Council's plugin put in"), "{said}");
    let again = world.ok("install");
    assert!(
        again.contains("Council's plugin already in place"),
        "{again}"
    );
    world.ok("uninstall");
    assert!(!world.home().join(PLUGINS).join("ai-council.js").exists());
    assert!(!world.home().join(PLUGINS).join("ai-council.json").exists());
    assert_eq!(
        world.read(&format!("{PLUGINS}/mine.js")),
        "// the person's plugin\n",
        "the person's plugin stays, and so does the directory holding it"
    );
}

#[test]
fn the_rules_are_a_file_of_council_s_own_in_kilo_s_rules_directory_and_mcp_is_in_kilo_jsonc() {
    let world = World::new();
    world.plant(".kilo/rules/mine.md", "# mine\n");
    world.plant(
        ".config/kilo/kilo.jsonc",
        "{\n  // the person's provider\n  \"provider\": {\"mine\": {}}\n}\n",
    );
    world.ok("install");
    let rules = world.read(".kilo/rules/ai-council.md");
    assert!(
        rules.starts_with("<!-- ai-council:begin") && rules.contains("connected to Kilo Code"),
        "{rules}"
    );
    let config = world.read(".config/kilo/kilo.jsonc");
    assert!(config.contains("// the person's provider"), "{config}");
    let without_comments: String = config
        .lines()
        .filter(|line| !line.trim_start().starts_with("//"))
        .collect::<Vec<_>>()
        .join("\n");
    let doc: Value = serde_json::from_str(&without_comments).unwrap();
    let bridge = &doc["mcp"]["ai-council"]["environment"];
    assert_eq!(bridge["AI_COUNCIL_MCP_URL"], URL, "the bridge (HK-7.43)");
    assert_eq!(doc["provider"]["mine"], json!({}));
    world.ok("uninstall");
    assert!(!world.home().join(".kilo/rules/ai-council.md").exists());
    assert_eq!(world.read(".kilo/rules/mine.md"), "# mine\n");
}

/// Amp's plugin is one file in its plugins directory with the hooks of each Amp event beside it; the
/// install says the hooks are not checked live (HK-D24).
#[test]
fn amp_s_plugin_is_a_single_file_beside_its_registration() {
    let world = World::new();
    world.plant(".config/amp/plugins/mine.js", "// the person's plugin\n");
    world.ok_for("amp", "install");
    assert_eq!(world.read(".config/amp/plugins/ai-council.js"), AMP_PLUGIN);
    let registration: Value =
        serde_json::from_str(&world.read(".config/amp/plugins/ai-council.json")).unwrap();
    assert_eq!(registration["agent"], "amp");
    assert_eq!(
        registration["hooks"]["agent.end"],
        json!([
            "completion-check",
            "finish-analysis",
            "knowledge-render-report"
        ])
    );
    world.ok_for("amp", "uninstall");
    assert!(!world
        .home()
        .join(".config/amp/plugins/ai-council.js")
        .exists());
    assert!(!world
        .home()
        .join(".config/amp/plugins/ai-council.json")
        .exists());
    assert_eq!(
        world.read(".config/amp/plugins/mine.js"),
        "// the person's plugin\n"
    );
}
