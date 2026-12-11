//! `council-hooks install deepseek-harness …`: Council's MCP server as a row of its own in DeepSeek
//! Harness's home patch layer (`${DSH_HOME:-~/.dsh}/cordis.patch.yml`, a YAML list of loader patch
//! entries applied to every profile), the skill in `${DSH_HOME}/skills`, the rules block in
//! `${DSH_HOME}/AGENTS.md`. The person's patches are real dsh files
//! (`tests/unit/test_hooks/agent_configs/deepseek_harness_*`): the owner's desktop profile patch and
//! the head and tail of the `@deepseek-ai/dsh-web-app` bundle patch of DeepSeek Harness 0.2.2-rc.5.
//! Council's hooks are its own Cordis plugin: `index.js` and `registration.json` in
//! `${DSH_HOME}/ai-council-hooks/ai-council/`, loaded by a second row of Council's in the same patch
//! whose `name` is the plugin's `file://` address.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use support::{stdout, write_executable, Sandbox};

const KEY: &str = "aic_dsh_pieces_test";
const URL: &str = "http://council.example/mcp";
const PATCH: &str = ".dsh/cordis.patch.yml";
const PLUGIN: &str = "// Council's plugin for DeepSeek Harness\nexport function apply() {}\n";
const BEGIN: &str = "<!-- ai-council:begin (written by AI Council's hook installer; its --uninstall takes this block out) -->";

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
        let plugin = world
            .home()
            .join(".claude/hooks/ai-council-conventions/dsh_plugin/ai-council.js");
        fs::create_dir_all(plugin.parent().unwrap()).unwrap();
        fs::write(plugin, PLUGIN).unwrap();
        fs::create_dir_all(world.program().parent().unwrap()).unwrap();
        write_executable(&world.program(), "#!/bin/sh\n");
        world
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
    }

    fn program(&self) -> PathBuf {
        self.home()
            .join(".claude/hooks/ai-council-bin/council-hooks")
    }

    fn plant(&self, place: &str, text: &str) -> PathBuf {
        let path = self.home().join(place);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, text).unwrap();
        path
    }

    fn read(&self, place: &str) -> String {
        fs::read_to_string(self.home().join(place)).unwrap_or_default()
    }

    fn said(&self, step: &str) -> (i32, String) {
        let mut args = vec!["install", "deepseek-harness", step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        (out.status.code().unwrap_or(-1), said)
    }

    fn ok(&self, step: &str) -> String {
        let (code, said) = self.said(step);
        assert_eq!(code, 0, "{said}");
        said
    }
}

fn real(name: &str) -> String {
    let file = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../tests/unit/test_hooks/agent_configs")
        .join(name);
    fs::read_to_string(file).unwrap()
}

/// Council's two rows as the program writes them — the one that loads its plugin from `dsh_home`,
/// then the MCP bridge — for a program at `program`.
fn rows(world: &World, dsh_home: &Path) -> String {
    format!("{}{}", hooks_row(dsh_home), mcp_row(&world.program()))
}

fn hooks_row(dsh_home: &Path) -> String {
    let index = dsh_home.join("ai-council-hooks/ai-council/index.js");
    format!(
        "- insert:\n    - id: ai-council-hooks\n      name: \"file://{}\"\n",
        index.display()
    )
}

/// Council's MCP row as the program writes it, for a program at `program`.
fn mcp_row(program: &Path) -> String {
    format!(
        "- insert:\n    - id: ai-council\n      name: \"@deepseek-ai/dsh-mcp-client\"\n      config:\n        \
         serverName: \"ai-council\"\n        transport: \"stdio\"\n        command: {}\n        \
         args: [\"mcp-bridge\"]\n        env:\n          AI_COUNCIL_MCP_URL: \"{URL}\"\n          \
         AI_COUNCIL_MCP_TOKEN: \"{KEY}\"\n",
        serde_json::Value::from(program.display().to_string())
    )
}

#[cfg(unix)]
fn private(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    fs::metadata(path).unwrap().permissions().mode() & 0o077 == 0
}

#[cfg(not(unix))]
fn private(_: &Path) -> bool {
    true
}

#[test]
fn a_machine_without_a_home_patch_gets_council_s_row_skill_and_rules_and_an_empty_list_back() {
    let world = World::new();
    let said = world.ok("install");
    assert_eq!(world.read(PATCH), rows(&world, &world.home().join(".dsh")));
    assert!(private(&world.home().join(PATCH)), "the file holds the key");
    assert!(said.contains("the ai-council server written"), "{said}");
    let skill = world.home().join(".dsh/skills/ai-council");
    assert!(skill.join("SKILL.md").is_file(), "{said}");
    let rules = world.read(".dsh/AGENTS.md");
    assert!(rules.starts_with(BEGIN), "{rules}");
    assert!(world.ok("install").contains("already as Council writes it"));
    world.ok("uninstall");
    assert_eq!(world.read(PATCH), "[]\n", "an empty patch list stays");
    assert!(!skill.exists());
    assert!(!world.read(".dsh/AGENTS.md").contains(BEGIN));
    world.ok("install");
    assert_eq!(
        world.read(PATCH),
        rows(&world, &world.home().join(".dsh")),
        "[] is an empty list"
    );
}

#[test]
fn the_person_s_patch_entries_stay_byte_for_byte_and_come_back_on_uninstall() {
    for fixture in [
        "deepseek_harness_desktop_patch.yml",
        "deepseek_harness_web_app_patch.yml",
    ] {
        let world = World::new();
        let theirs = real(fixture);
        world.plant(PATCH, &theirs);
        world.ok("install");
        let after = world.read(PATCH);
        assert_eq!(
            after,
            format!("{theirs}{}", rows(&world, &world.home().join(".dsh"))),
            "{fixture}"
        );
        world.ok("uninstall");
        assert_eq!(world.read(PATCH), theirs, "{fixture}");
    }
}

#[test]
fn a_rerun_replaces_council_s_row_in_its_place_and_a_run_without_a_key_keeps_the_key() {
    let mut world = World::new();
    let theirs = real("deepseek_harness_desktop_patch.yml");
    let stale = "- insert:\n    - id: ai-council\n      name: \"@deepseek-ai/dsh-mcp-client\"\n      config:\n        \
                 command: /old\n        env:\n          AI_COUNCIL_MCP_TOKEN: \"aic_dsh_pieces_test\"\n";
    let tail = "- id: hmr\n  disabled: true\n";
    world.plant(PATCH, &format!("{theirs}{stale}{tail}"));
    world.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    world.ok("install");
    assert_eq!(
        world.read(PATCH),
        format!(
            "{theirs}{}{tail}{}",
            mcp_row(&world.program()),
            hooks_row(&world.home().join(".dsh"))
        ),
        "the MCP row is replaced where it stood, the new plugin row goes at the end"
    );
}

#[test]
fn the_person_s_own_override_of_council_s_row_is_left_as_they_wrote_it() {
    let world = World::new();
    let theirs = "# keep Council's server off for now\n- id: ai-council\n  disabled: true\n";
    world.plant(PATCH, theirs);
    world.ok("install");
    assert_eq!(
        world.read(PATCH),
        format!("{theirs}{}", rows(&world, &world.home().join(".dsh")))
    );
    world.ok("uninstall");
    assert_eq!(world.read(PATCH), theirs);
}

#[test]
fn a_patch_the_line_reader_cannot_be_sure_of_is_refused_and_left_alone() {
    for (theirs, why) in [
        ("[{id: hmr, disabled: true}]\n", "flow"),
        ("hmr:\n  disabled: true\n", "not a list"),
        ("- id: hmr\n\tdisabled: true\n", "tab"),
        (
            "- id: hmr\n---\n- id: timer\n",
            "more than one YAML document",
        ),
    ] {
        let world = World::new();
        world.plant(PATCH, theirs);
        let (code, said) = world.said("install");
        assert_eq!(code, 1, "{why}: {said}");
        assert!(said.contains(why), "{why}: {said}");
        assert_eq!(world.read(PATCH), theirs, "{why}");
        assert!(
            !world.home().join(".dsh/ai-council-hooks").exists(),
            "{why}: no plugin file without the row that loads it"
        );
    }
}

/// Each of Council's rows is a piece of its own: the person's entry holding the MCP row refuses that
/// row alone, and the plugin's row, which stands nowhere in it, is put in all the same.
#[test]
fn an_entry_of_the_person_s_holding_council_s_mcp_row_refuses_that_row_alone() {
    let world = World::new();
    let theirs = "- insert:\n    - id: mine\n    - id: ai-council\n      name: x\n";
    world.plant(PATCH, theirs);
    let (code, said) = world.said("install");
    assert_eq!(code, 1, "{said}");
    assert!(said.contains("stands in an entry of yours"), "{said}");
    assert_eq!(
        world.read(PATCH),
        format!("{theirs}{}", hooks_row(&world.home().join(".dsh")))
    );
}

#[test]
fn dsh_home_moves_every_place() {
    let mut world = World::new();
    let home = world.home().join("elsewhere");
    world.sandbox.set("DSH_HOME", home.to_str().unwrap());
    world.ok("install");
    assert_eq!(
        fs::read_to_string(home.join("cordis.patch.yml")).unwrap(),
        rows(&world, &home)
    );
    assert!(home.join("ai-council-hooks/ai-council/index.js").is_file());
    assert!(home.join("skills/ai-council/SKILL.md").is_file());
    assert!(home.join("AGENTS.md").is_file());
    assert!(!world.home().join(".dsh").exists());
}

#[test]
fn the_plugin_is_a_copy_of_council_s_with_its_registration_and_goes_with_its_row() {
    let world = World::new();
    let said = world.ok("install");
    let dir = world.home().join(".dsh/ai-council-hooks/ai-council");
    assert_eq!(fs::read_to_string(dir.join("index.js")).unwrap(), PLUGIN);
    let registration: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(dir.join("registration.json")).unwrap()).unwrap();
    assert_eq!(
        registration["program"],
        world.program().display().to_string()
    );
    assert_eq!(registration["agent"], "deepseek-harness");
    assert_eq!(registration["hooks"]["agent/pre-step"][0], "update-notice");
    assert!(said.contains("the ai-council-hooks row written"), "{said}");
    let mine = dir.join("mine.txt");
    fs::write(&mine, "kept").unwrap();
    let said = world.ok("uninstall");
    assert!(
        said.contains("the ai-council-hooks row taken out"),
        "{said}"
    );
    assert!(!dir.join("index.js").exists() && !dir.join("registration.json").exists());
    assert!(mine.is_file(), "a file the person put there stays");
}

/// The row names the plugin by an address the loader imports: a space in the path is encoded.
#[test]
fn a_plugin_under_a_path_with_a_space_is_named_by_an_encoded_address() {
    let mut world = World::new();
    let home = world.home().join("with space");
    world.sandbox.set("DSH_HOME", home.to_str().unwrap());
    world.ok("install");
    let patch = fs::read_to_string(home.join("cordis.patch.yml")).unwrap();
    assert!(
        patch.contains("/with%20space/ai-council-hooks/ai-council/index.js\""),
        "{patch}"
    );
}
