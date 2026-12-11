//! `council-hooks install claude-desktop …`: the plugin Council puts on the machine for Claude
//! Desktop's Cowork (HK-7.32, 2026-12-10). Chat has no hooks and the Code tab is Claude Code on this
//! machine (the `claude-code` target); Cowork loads `hooks/hooks.json` of a plugin, and a plugin
//! reaches chat and Cowork only from the claude.ai account — so the installer writes the plugin and
//! the zip of it, and the person uploads the zip once.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use support::{stdout, Sandbox};

const KEY: &str = "aic_desktop_install_test";
const URL: &str = "http://council.example/mcp";
/// The hooks the table for Claude Code names — the plugin must register exactly these, since Cowork
/// runs them in Claude Code's engine.
const CLAUDE_CODE_TABLE: &str = include_str!("../hook-registrations.json");

/// Whether `command` runs `hook` with this agent named: the plugin's commands end their shell
/// script with `exec "<program>" --agent claude-desktop <hook>'`.
fn runs(command: &str, hook: &str) -> bool {
    command.contains(&format!("--agent claude-desktop {hook}'"))
}

struct World {
    sandbox: Sandbox,
}

impl World {
    fn new() -> Self {
        let mut sandbox = Sandbox::new();
        sandbox.set("AI_COUNCIL_API_TOKEN", KEY);
        let world = Self { sandbox };
        let program = world.program();
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        support::write_executable(&program, "#!/bin/sh\nexit 0\n");
        world
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
    }

    fn program(&self) -> PathBuf {
        self.home()
            .join(".claude/hooks/ai-council-bin/council-hooks")
    }

    fn dir(&self) -> PathBuf {
        self.home().join(".claude/hooks/ai-council-desktop")
    }

    fn read(&self, place: &str) -> String {
        fs::read_to_string(self.dir().join(place)).unwrap_or_default()
    }

    fn hooks(&self) -> Value {
        serde_json::from_str(&self.read("hooks/hooks.json")).expect("hooks/hooks.json: not JSON")
    }

    fn ok(&self, step: &str) -> String {
        let mut args = vec!["install", "claude-desktop", step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{said}");
        said
    }

    /// One hook's command, as the plugin hands it to Claude Code.
    fn command(&self, event: &str, hook: &str) -> String {
        let groups = self.hooks()["hooks"][event]
            .as_array()
            .unwrap_or_else(|| panic!("{event}: no groups"))
            .clone();
        groups
            .iter()
            .map(|group| group["hooks"][0]["command"].as_str().unwrap_or_default())
            .find(|command| runs(command, hook))
            .unwrap_or_else(|| panic!("{event}: {hook} is not registered"))
            .to_owned()
    }
}

#[test]
fn the_plugin_is_claude_code_s_form_and_says_whose_it_is() {
    let world = World::new();
    let said = world.ok("install");
    assert!(said.contains("[ok] Claude Desktop: "), "{said}");
    let manifest: Value =
        serde_json::from_str(&world.read(".claude-plugin/plugin.json")).expect("not JSON");
    assert_eq!(manifest["name"], "ai-council");
    assert_eq!(manifest["license"], "Apache-2.0");
    assert!(manifest["description"]
        .as_str()
        .is_some_and(|text| !text.is_empty()));
    let hooks = world.hooks();
    let events = [
        "SessionStart",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "Stop",
        "SessionEnd",
    ];
    for event in events {
        assert!(
            hooks["hooks"][event]
                .as_array()
                .is_some_and(|groups| !groups.is_empty()),
            "{event}"
        );
    }
    assert!(world
        .command("PreToolUse", "kb-gate")
        .contains("--agent claude-desktop kb-gate"));
}

/// The plugin is Claude Code's own registration, row for row: Cowork runs these hooks in Claude
/// Code's engine, so a row that moved there and not here — or the other way — is a defect.
#[test]
fn the_plugin_registers_exactly_the_rows_claude_code_has() {
    let world = World::new();
    world.ok("install");
    let table: Value = serde_json::from_str(CLAUDE_CODE_TABLE).expect("the table: not JSON");
    let rows = table["claude-code"].as_array().expect("the table's rows");
    let registered_hooks = world.hooks();
    let mut registered = 0;
    for row in rows {
        let event = row["event"].as_str().unwrap_or_default();
        let hook = row["hook"].as_str().unwrap_or_default();
        let group = registered_hooks["hooks"][event]
            .as_array()
            .unwrap_or_else(|| panic!("{event}: no groups"))
            .iter()
            .find(|group| {
                group["hooks"][0]["command"]
                    .as_str()
                    .is_some_and(|command| runs(command, hook))
            })
            .unwrap_or_else(|| panic!("{event}: {hook} is not in the plugin"));
        assert_eq!(group["hooks"][0]["timeout"], row["timeout"], "{hook}");
        assert_eq!(group["hooks"][0]["async"], row["async"], "{hook}");
        assert_eq!(group["matcher"], row["matcher"], "{hook}");
        registered += 1;
    }
    assert_eq!(registered, 27, "the table holds 27 rows");
}

/// A Cowork session in the cloud runs where Council was never installed: a hook there must do
/// nothing at all — no output, no failure — or the person meets `command not found` from a hook
/// nobody could check (HK-D26).
#[cfg(unix)]
#[test]
fn the_hook_command_is_silent_where_the_program_is_not() {
    let world = World::new();
    world.ok("install");
    fs::remove_file(world.program()).unwrap();
    let command = world.command("SessionStart", "session-marker");
    let out = std::process::Command::new("sh")
        .arg("-c")
        .arg(&command)
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(0), "{command}");
    assert!(out.stdout.is_empty(), "it printed: {out:?}");
    assert!(out.stderr.is_empty(), "it printed: {out:?}");
}

/// Where the program is, the command runs it and hands its exit code back — a refusal and a held
/// turn are exit codes, so the wrapper may not swallow either.
#[cfg(unix)]
#[test]
fn the_hook_command_runs_the_program_with_the_agent_named() {
    let world = World::new();
    world.ok("install");
    let said = world.home().join("said.txt");
    support::write_executable(
        &world.program(),
        &format!(
            "#!/bin/sh\nprintf '%s\\n' \"$@\" > {}\nexit 2\n",
            said.display()
        ),
    );
    let command = world.command("PreToolUse", "kb-gate");
    let out = std::process::Command::new("sh")
        .arg("-c")
        .arg(&command)
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(2), "{out:?}");
    assert_eq!(
        fs::read_to_string(&said).unwrap(),
        "--agent\nclaude-desktop\nkb-gate\n"
    );
}

#[test]
fn the_zip_holds_the_plugin_s_two_files() {
    let world = World::new();
    world.ok("install");
    let zip = fs::read(world.dir().join("ai-council.zip")).expect("no zip");
    assert_eq!(&zip[..4], b"PK\x03\x04");
    for name in [".claude-plugin/plugin.json", "hooks/hooks.json"] {
        assert!(
            zip.windows(name.len()).any(|at| at == name.as_bytes()),
            "{name} is not in the archive"
        );
    }
}

#[test]
fn a_second_install_changes_nothing_and_the_uninstall_takes_the_plugin_out() {
    let world = World::new();
    world.ok("install");
    // The archive is compared as bytes: the rest is text.
    let zip = fs::read(world.dir().join("ai-council.zip")).unwrap();
    let manifest = world.read(".claude-plugin/plugin.json");
    let hooks = world.read("hooks/hooks.json");
    world.ok("install");
    assert_eq!(world.read(".claude-plugin/plugin.json"), manifest);
    assert_eq!(world.read("hooks/hooks.json"), hooks);
    assert_eq!(fs::read(world.dir().join("ai-council.zip")).unwrap(), zip);
    world.ok("uninstall");
    assert!(!world.dir().exists(), "the plugin's directory stays behind");
}
