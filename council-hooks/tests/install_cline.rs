//! `council-hooks install cline …` (HK-7.35 part 13): Cline runs one file per event from
//! `~/Documents/Cline/Hooks`, reading its `#!` line itself and appending the file's path (measured on
//! Cline CLI 3.0.76), so Council's hooks are a file per event — `#!<program> hook-file` and the
//! event's registration after it; MCP is the bridge in `cline_mcp_settings.json`; the rules a file of
//! Council's own in `~/Documents/Cline/Rules`.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use support::{stdout, Sandbox};

const KEY: &str = "aic_cline_install_test";
const URL: &str = "http://council.example/mcp";
const HOOKS: &str = "Documents/Cline/Hooks";
const MCP: &str = ".cline/data/settings/cline_mcp_settings.json";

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

    fn run(&self, step: &str) -> (Option<i32>, String) {
        let mut args = vec!["install", "cline", step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        (out.status.code(), said)
    }

    fn ok(&self, step: &str) -> String {
        let (code, said) = self.run(step);
        assert_eq!(code, Some(0), "{said}");
        said
    }

    /// The registration after a hook file's `#!` line.
    fn registration(&self, event: &str) -> Value {
        let text = self.read(&format!("{HOOKS}/{event}"));
        let (first, body) = text.split_once('\n').expect("a #! line and a body");
        assert_eq!(first, format!("#!{} hook-file", self.program().display()));
        serde_json::from_str(body).unwrap()
    }
}

fn hook_names(registration: &Value) -> String {
    let rows = registration["hooks"].as_array().unwrap();
    let names: Vec<&str> = rows
        .iter()
        .map(|row| row["hook"].as_str().unwrap())
        .collect();
    names.join(" ")
}

#[test]
fn each_event_is_a_file_that_runs_the_program_with_its_hooks() {
    let world = World::new();
    let said = world.ok("install");
    assert!(said.contains("Council's hook files put in"), "{said}");
    let post = world.registration("PostToolUse");
    assert_eq!(post["agent"], "cline");
    assert_eq!(post["event"], "PostToolUse");
    assert_eq!(
        hook_names(&post),
        "update-notice doc-reminder knowledge-tree knowledge-provenance session-link reanalyze \
         agent-telemetry"
    );
    assert_eq!(
        post["hooks"][5]["matcher"],
        "^(run_commands|execute_command|editor|write_to_file|replace_in_file)$"
    );
    let start = world.registration("TaskStart");
    assert_eq!(start["hooks"][0]["hook"], "self-update");
    for event in ["TaskComplete", "SessionShutdown"] {
        world.registration(event);
    }
    let again = world.ok("install");
    assert!(
        again.contains("Council's hook files already in place"),
        "{again}"
    );
}

/// Cline reads nothing a hook prints on UserPromptSubmit, and no hook of Council's runs before a call
/// for Cline, so those events get no file; the files are executable for a host that runs them itself.
#[test]
fn only_the_events_with_council_s_hooks_get_a_file_and_it_is_executable() {
    let world = World::new();
    world.ok("install");
    for absent in ["PreToolUse", "UserPromptSubmit"] {
        assert!(
            !world.home().join(HOOKS).join(absent).exists(),
            "no hook of Council's runs on {absent} for Cline"
        );
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = fs::metadata(world.home().join(HOOKS).join("TaskStart"))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o111, 0o111, "a host that runs the file itself can");
    }
}

#[test]
fn mcp_is_the_bridge_and_the_rules_a_file_of_council_s_own() {
    let world = World::new();
    world.plant(
        MCP,
        "{\"mcpServers\": {\"mine\": {\"type\": \"stdio\", \"command\": \"x\"}}}\n",
    );
    world.ok("install");
    let doc: Value = serde_json::from_str(&world.read(MCP)).unwrap();
    let server = &doc["mcpServers"]["ai-council"];
    assert_eq!(server["type"], "stdio");
    assert_eq!(server["command"], world.program().display().to_string());
    assert_eq!(server["args"][0], "mcp-bridge");
    assert_eq!(doc["mcpServers"]["mine"]["command"], "x");
    let rules = world.read("Documents/Cline/Rules/ai-council.md");
    assert!(rules.contains("connected to Cline"), "{rules}");
    world.ok("uninstall");
    let doc: Value = serde_json::from_str(&world.read(MCP)).unwrap();
    assert!(doc["mcpServers"]["ai-council"].is_null());
    assert!(!world
        .home()
        .join("Documents/Cline/Rules/ai-council.md")
        .exists());
}

#[test]
fn a_hook_file_of_the_person_s_is_never_replaced_and_survives_the_uninstall() {
    let world = World::new();
    world.plant(&format!("{HOOKS}/PostToolUse"), "#!/bin/sh\necho mine\n");
    let (code, said) = world.run("install");
    assert_ne!(code, Some(0), "{said}");
    assert!(
        said.contains("PostToolUse already there and not Council's"),
        "{said}"
    );
    assert_eq!(
        world.read(&format!("{HOOKS}/PostToolUse")),
        "#!/bin/sh\necho mine\n"
    );
    world.ok("uninstall");
    assert_eq!(
        world.read(&format!("{HOOKS}/PostToolUse")),
        "#!/bin/sh\necho mine\n"
    );
}

#[test]
fn the_uninstall_takes_out_council_s_files_and_leaves_the_person_s() {
    let world = World::new();
    world.plant(&format!("{HOOKS}/PreToolUse"), "#!/bin/sh\necho mine\n");
    world.ok("install");
    world.ok("uninstall");
    for event in [
        "TaskStart",
        "PostToolUse",
        "TaskComplete",
        "SessionShutdown",
    ] {
        assert!(!world.home().join(HOOKS).join(event).exists(), "{event}");
    }
    assert_eq!(
        world.read(&format!("{HOOKS}/PreToolUse")),
        "#!/bin/sh\necho mine\n"
    );
}

/// Cline splits a `#!` line at spaces, so a program whose path has one would be run as two words.
#[test]
fn a_program_path_with_a_space_is_refused_in_words() {
    let mut world = World::new();
    let spaced = world.home().join("my hooks");
    world
        .sandbox
        .set("AI_COUNCIL_HOOKS_ROOT", spaced.to_str().unwrap());
    let program = spaced.join("ai-council-bin/council-hooks");
    fs::create_dir_all(program.parent().unwrap()).unwrap();
    support::write_executable(&program, "#!/bin/sh\n");
    let package = spaced.join("ai-council-conventions/skills/ai-council");
    fs::create_dir_all(&package).unwrap();
    fs::write(package.join("SKILL.md"), "the skill\n").unwrap();
    let (code, said) = world.run("install");
    assert_ne!(code, Some(0), "{said}");
    assert!(
        said.contains("splits a hook file's #! line at spaces"),
        "{said}"
    );
    assert!(!world.home().join(HOOKS).join("TaskStart").exists());
}
