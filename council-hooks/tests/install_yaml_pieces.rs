//! `council-hooks install <agent> …` for the agents whose settings are YAML: goose's extension in
//! `config.yaml`, Hermes's MCP server and its `hooks.pre_llm_call` item, and — only taken out, the
//! agent being retired (HK-D19) — Aider's own rules file listed in `read:` of `~/.aider.conf.yml`.
//! The person's files are the ones the agents' documentation shows
//! (`tests/unit/test_hooks/agent_configs/goose_config.yaml`; Hermes's `hooks.md`; aider's
//! conventions page); every file must give back its bytes when Council is taken out.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use support::{stdout, Sandbox};

const KEY: &str = "aic_yaml_pieces_test";
const URL: &str = "http://council.example/mcp";
const GOOSE_FILE: &str = ".config/goose/config.yaml";
const HERMES_FILE: &str = ".hermes/config.yaml";
const AIDER_FILE: &str = ".aider.conf.yml";
/// hooks.md of hermes-agent 0.23.3, worked example 3: a `pre_llm_call` hook of the person's own.
const HERMES_DOCS: &str = "model:\n  provider: custom\nhooks:\n  pre_llm_call:\n    - command: \"~/.hermes/agent-hooks/inject-cwd-context.sh\"\nmcp_servers:\n  mine:\n    command: my-server\n";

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
        world
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
    }

    fn program(&self) -> PathBuf {
        self.home()
            .join(".claude/hooks/ai-council-bin/council-hooks")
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

    fn read(&self, place: &str) -> String {
        fs::read_to_string(self.home().join(place)).unwrap_or_default()
    }

    /// The step's output, stdout and stderr together, and its exit code.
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

fn goose_docs() -> String {
    let file = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../tests/unit/test_hooks/agent_configs/goose_config.yaml");
    fs::read_to_string(file).unwrap()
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
fn goose_gets_council_s_extension_after_the_person_s_and_its_bytes_back_on_uninstall() {
    let world = World::new();
    world.put_program();
    let config = world.plant(GOOSE_FILE, &goose_docs());
    let said = world.ok("goose", "install");
    let after = world.read(GOOSE_FILE);
    assert!(
        after.starts_with(goose_docs().trim_end()),
        "the person's lines stay"
    );
    let program = world.program().display().to_string();
    for line in [
        "  ai-council:\n    enabled: true\n    type: \"stdio\"\n".to_owned(),
        "    timeout: 300\n".to_owned(),
        format!("    cmd: \"{program}\"\n    args: [\"mcp-bridge\"]\n"),
        "    envs:\n      AI_COUNCIL_MCP_URL: \"http://council.example/mcp\"\n".to_owned(),
        "      AI_COUNCIL_MCP_TOKEN: \"aic_yaml_pieces_test\"\n".to_owned(),
    ] {
        assert!(after.contains(&line), "{line}\n{after}");
    }
    assert!(private(&config), "the file holds the key");
    assert!(said.contains("the ai-council server written"), "{said}");
    assert!(world
        .ok("goose", "install")
        .contains("already as Council writes it"));
    world.ok("goose", "uninstall");
    assert_eq!(world.read(GOOSE_FILE), goose_docs());
}

#[test]
fn goose_without_a_key_keeps_the_key_written_and_a_first_run_writes_nothing() {
    let mut world = World::new();
    world.put_program();
    world.plant(GOOSE_FILE, &goose_docs());
    world.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    let (code, said) = world.said("goose", "install");
    assert_eq!(code, 1, "{said}");
    assert!(said.contains("Goose: no API key was given"), "{said}");
    assert_eq!(world.read(GOOSE_FILE), goose_docs());
    world.sandbox.set("AI_COUNCIL_API_TOKEN", KEY);
    world.ok("goose", "install");
    world.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    let again = world.ok("goose", "install");
    assert!(again.contains("already as Council writes it"), "{again}");
}

#[test]
fn a_goose_config_the_line_reader_cannot_be_sure_of_is_left_and_named() {
    let world = World::new();
    let text = "extensions: {}\n";
    let config = world.plant(GOOSE_FILE, text);
    let (code, said) = world.said("goose", "install");
    assert_eq!(code, 1, "{said}");
    assert!(
        said.contains(&format!(
            "{}: \"extensions\" has its value",
            config.display()
        )) && said.contains("it was not changed"),
        "{said}"
    );
    assert_eq!(world.read(GOOSE_FILE), text);
}

/// update-notice beside the person's own `pre_llm_call` hook, self-update on `on_session_start`
/// (HK-7.34), and Council's MCP server.
fn hermes_hooks_lie_beside_the_person_s(world: &World) {
    let after = world.read(HERMES_FILE);
    let program = world.program();
    let item = format!(
        "    - command: \"~/.hermes/agent-hooks/inject-cwd-context.sh\"\n    - command: \"{} --agent hermes update-notice\"\n      timeout: 5\n",
        program.display()
    );
    assert!(after.contains(&item), "{after}");
    let update = format!(
        "  on_session_start:\n    - command: \"{} --agent hermes self-update\"\n      timeout: 5\n",
        program.display()
    );
    assert!(after.contains(&update), "{after}");
    assert!(
        after.contains("  ai-council:\n    url: \"http://council.example/mcp\"\n"),
        "{after}"
    );
}

#[test]
fn hermes_gets_the_program_s_hook_beside_the_person_s_own_and_the_approval_is_said() {
    let world = World::new();
    world.put_program();
    world.plant(HERMES_FILE, HERMES_DOCS);
    let said = world.ok("hermes", "install");
    hermes_hooks_lie_beside_the_person_s(&world);
    assert!(
        said.contains(
            "the update-notice, self-update hooks registered. Hermes runs each of them only once you approve it"
        ),
        "{said}"
    );
    assert!(!world
        .home()
        .join(".hermes/shell-hooks-allowlist.json")
        .exists());
    let again = world.ok("hermes", "install");
    assert!(
        again.contains("the update-notice, self-update hooks already in place."),
        "{again}"
    );
    world.ok("hermes", "uninstall");
    assert_eq!(world.read(HERMES_FILE), HERMES_DOCS);
}

#[test]
fn hermes_without_a_key_names_the_variable_hermes_substitutes() {
    let mut world = World::new();
    world.put_program();
    world.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    world.ok("hermes", "install");
    assert!(world
        .read(HERMES_FILE)
        .contains("Authorization: \"Bearer ${AI_COUNCIL_API_TOKEN}\""));
}

#[test]
fn hermes_without_the_program_gets_no_hook_and_it_is_said() {
    let world = World::new();
    world.plant(HERMES_FILE, HERMES_DOCS);
    let (code, said) = world.said("hermes", "install");
    assert_eq!(code, 1, "{said}");
    assert!(
        said.contains("the hook program is not at") && said.contains("no hook was registered"),
        "{said}"
    );
    assert!(!world.read(HERMES_FILE).contains("update-notice"));
}

#[test]
fn a_hermes_event_held_in_flow_form_is_left_and_named() {
    let world = World::new();
    world.put_program();
    let text = "hooks:\n  pre_llm_call: []\n";
    world.plant(HERMES_FILE, text);
    let (code, said) = world.said("hermes", "install");
    assert_eq!(code, 1, "{said}");
    assert!(
        said.contains("was not changed: \"hooks.pre_llm_call\" holds its value"),
        "{said}"
    );
    assert!(!world.read(HERMES_FILE).contains("update-notice"));
}

/// Council's own rules file for Aider as the program wrote it before Aider was retired.
const RECORDED_RULES: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/tests/fixtures/retired/home/.aider/ai-council.md"
);

/// What an install made of the person's `read:` before Aider was retired: Council's own file listed
/// last (the form `yaml_block.put_item` wrote, `council-hooks/tests/fixtures/retired/`).
fn listed_by_an_earlier_install(world: &World, person: &str) -> PathBuf {
    let rules = world.home().join(".aider/ai-council.md");
    fs::create_dir_all(rules.parent().unwrap()).unwrap();
    fs::copy(RECORDED_RULES, &rules).unwrap();
    let close = person.find(']').unwrap();
    let listed = format!(
        "{}, \"{}\"{}",
        &person[..close],
        rules.display(),
        &person[close..]
    );
    world.plant(AIDER_FILE, &listed);
    rules
}

#[test]
fn aider_is_retired_so_council_s_listed_file_is_taken_out_and_nothing_is_put_in() {
    let world = World::new();
    let person = "read: [CONVENTIONS.md, anotherfile.txt]\nmodel: sonnet\n";
    let rules = listed_by_an_earlier_install(&world, person);

    let (code, said) = world.said("aider", "install");

    assert_eq!(code, 2, "{said}");
    assert!(
        said.contains("AI Council no longer supports Aider"),
        "{said}"
    );
    world.ok("aider", "uninstall");
    assert_eq!(world.read(AIDER_FILE), person);
    assert!(!rules.exists(), "Council's own file goes with it");
}

#[test]
fn an_aider_config_holding_only_council_s_item_goes_with_the_uninstall() {
    let world = World::new();
    let rules = world.home().join(".aider/ai-council.md");
    fs::create_dir_all(rules.parent().unwrap()).unwrap();
    fs::copy(RECORDED_RULES, &rules).unwrap();
    world.plant(AIDER_FILE, &format!("read:\n  - \"{}\"\n", rules.display()));
    world.ok("aider", "uninstall");
    assert!(!world.home().join(AIDER_FILE).exists());
}

#[test]
fn a_read_holding_one_file_of_the_person_s_is_left_as_it_is() {
    let world = World::new();
    let text = "read: CONVENTIONS.md\n";
    world.plant(AIDER_FILE, text);
    world.ok("aider", "uninstall");
    assert_eq!(world.read(AIDER_FILE), text);
}

#[test]
fn describe_names_the_yaml_places() {
    let world = World::new();
    let home = world.home();
    let hermes = world.ok("hermes", "describe");
    for line in [
        format!(
            "      hooks     {} (hooks.pre_llm_call: update-notice)",
            home.join(HERMES_FILE).display()
        ),
        format!(
            "      hooks     {} (hooks.on_session_start: self-update)",
            home.join(HERMES_FILE).display()
        ),
        format!(
            "      MCP       {} (mcp_servers.ai-council)",
            home.join(HERMES_FILE).display()
        ),
        "Hermes reads MCP servers only with its mcp extra installed".to_owned(),
    ] {
        assert!(hermes.contains(&line), "{line}\n{hermes}");
    }
}
