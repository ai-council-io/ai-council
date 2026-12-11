//! `council-hooks install claude-code uninstall|describe`: taking out only what the Claude Code
//! target put in — the registrations that run from Council's tree, the `env` keys it writes, the
//! `ai-council` server, the skill and command links into the package — and naming where it writes.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Output;

use serde_json::{json, Value};

use support::{stdout, Sandbox};

fn home(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("HOME"))
}

fn write_json(path: &Path, doc: &Value) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, serde_json::to_string_pretty(doc).unwrap()).unwrap();
}

fn read_json(path: &Path) -> Value {
    serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap()
}

fn run(sandbox: &Sandbox, step: &str, link: Option<&Path>) -> Output {
    let shown = link.map(|path| path.display().to_string());
    let mut args = vec!["install", "claude-code", step];
    if let Some(scripts) = &shown {
        args.extend(["--link", scripts]);
    }
    sandbox.program(&args)
}

#[cfg(unix)]
fn symlink(target: &Path, link: &Path) {
    fs::create_dir_all(link.parent().unwrap()).unwrap();
    std::os::unix::fs::symlink(target, link).unwrap();
}

/// A person's own hook, beside Council's in the same group.
fn theirs() -> Value {
    json!({"type": "command", "command": "/usr/local/bin/my-hook"})
}

/// The settings an install left: Council's hooks beside one of the person's, and its env keys.
fn settings_installed(program: &str) -> Value {
    let ours = |hook: &str| json!({"type": "command", "command": program, "args": ["--agent", "claude-code", hook]});
    json!({
        "model": "opus",
        "hooks": {
            "PreToolUse": [{"matcher": "Read", "hooks": [ours("kb-gate"), theirs()]}],
            "Stop": [{"matcher": "", "hooks": [ours("completion-check")]}],
        },
        "env": {"AI_COUNCIL_URL": "https://c", "AI_COUNCIL_MCP_URL": "https://c/mcp",
                "AI_COUNCIL_API_TOKEN": "aic_x", "MINE": "1"},
    })
}

/// What an install left in `home`, among things of the person's own; the link of theirs is returned.
#[cfg(unix)]
fn installed(home: &Path) -> PathBuf {
    let hooks = home.join(".claude/hooks");
    let program = hooks.join("ai-council-bin/council-hooks");
    let settings = settings_installed(&program.display().to_string());
    write_json(&home.join(".claude/settings.json"), &settings);
    let servers = json!({"ai-council": {"type": "stdio"}, "other": {"command": "x"}});
    write_json(
        &home.join(".claude.json"),
        &json!({"mcpServers": servers, "numStartups": 2}),
    );
    let package = hooks.join("ai-council-conventions");
    let claude = home.join(".claude");
    symlink(
        &package.join("skills/ai-council"),
        &claude.join("skills/ai-council"),
    );
    symlink(
        &package.join("commands/c.md"),
        &claude.join("commands/c.md"),
    );
    let foreign = claude.join("skills/mine");
    symlink(Path::new("/opt/mine"), &foreign);
    foreign
}

#[cfg(unix)]
#[test]
fn uninstall_takes_out_only_what_council_put_in() {
    let sandbox = Sandbox::new();
    let home = home(&sandbox);
    let foreign = installed(&home);

    let out = run(&sandbox, "uninstall", None);
    let said = stdout(&out);
    assert_eq!(out.status.code(), Some(0), "{said}");

    let expected = json!({
        "model": "opus",
        "hooks": {"PreToolUse": [{"matcher": "Read", "hooks": [theirs()]}]},
        "env": {"MINE": "1"},
    });
    assert_eq!(
        read_json(&home.join(".claude/settings.json")),
        expected,
        "{said}"
    );
    assert_eq!(
        read_json(&home.join(".claude.json")),
        json!({"mcpServers": {"other": {"command": "x"}}, "numStartups": 2})
    );
    assert!(fs::symlink_metadata(home.join(".claude/skills/ai-council")).is_err());
    assert!(fs::symlink_metadata(home.join(".claude/commands/c.md")).is_err());
    assert!(fs::symlink_metadata(&foreign).is_ok(), "theirs was taken");
    assert!(said.contains("removed what AI Council had put there; the rest is kept"));
}

#[cfg(unix)]
#[test]
fn a_checkout_s_project_commands_are_taken_out_too() {
    let sandbox = Sandbox::new();
    let scripts = sandbox.path().join("checkout/scripts");
    let commands = scripts.parent().unwrap().join(".claude/commands");
    symlink(
        &scripts.join("hooks/ai-council-conventions/commands/c.md"),
        &commands.join("c.md"),
    );

    let out = run(&sandbox, "uninstall", Some(&scripts));

    assert_eq!(out.status.code(), Some(0));
    assert!(fs::symlink_metadata(commands.join("c.md")).is_err());
}

#[test]
fn a_settings_file_that_is_not_json_is_left_and_said() {
    let sandbox = Sandbox::new();
    let settings = home(&sandbox).join(".claude/settings.json");
    fs::create_dir_all(settings.parent().unwrap()).unwrap();
    fs::write(&settings, "{ not json").unwrap();

    let out = run(&sandbox, "uninstall", None);

    assert_eq!(out.status.code(), Some(0));
    assert_eq!(fs::read_to_string(&settings).unwrap(), "{ not json");
    assert!(
        stdout(&out).contains("is not JSON, so it was left as it is"),
        "{}",
        stdout(&out)
    );
}

#[test]
fn nothing_installed_is_nothing_to_take_out() {
    let sandbox = Sandbox::new();

    let out = run(&sandbox, "uninstall", None);

    assert_eq!(
        out.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert!(!home(&sandbox).join(".claude/settings.json").exists());
    assert!(!home(&sandbox).join(".claude.json").exists());
}

#[test]
fn describe_names_each_place_the_target_writes() {
    let mut sandbox = Sandbox::new();
    let config = sandbox.path().join("config");
    sandbox.set("CLAUDE_CONFIG_DIR", &config.display().to_string());
    let scripts = sandbox.path().join("checkout/scripts");

    let user = stdout(&run(&sandbox, "describe", None));
    let checkout = stdout(&run(&sandbox, "describe", Some(&scripts)));

    let c = config.display();
    assert_eq!(
        user,
        format!(
            "      hooks     {c}/settings.json\n      MCP       {c}/.claude.json (server ai-council)\n      skill     {c}/skills/ai-council\n      commands  {c}/commands\n"
        )
    );
    let project = scripts.parent().unwrap().join(".claude/commands");
    assert!(
        checkout.ends_with(&format!("      commands  {}\n", project.display())),
        "{checkout}"
    );
}

/// Settings a person had before Council, put through the install's own `hooks` step (which writes
/// the `env` block) and then the uninstall: what is left is what they had. Measured on the Windows
/// VM 2026-11-27: the uninstall left an `"env": {}` the person never had.
#[test]
fn settings_put_through_an_install_and_its_uninstall_are_what_the_person_had() {
    let mut sandbox = Sandbox::new();
    let empty = sandbox.path().join("empty-path");
    fs::create_dir_all(&empty).unwrap();
    sandbox.set("PATH", &empty.display().to_string());
    sandbox.set("AI_COUNCIL_URL", "http://council.test/");
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_x");
    let settings = home(&sandbox).join(".claude/settings.json");
    let before = json!({"autoUpdatesChannel": "latest"});
    write_json(&settings, &before);
    let hooks = sandbox.program(&[
        "install",
        "claude-code",
        "hooks",
        "--mcp-url",
        "http://council.test/mcp",
    ]);
    assert_eq!(hooks.status.code(), Some(0), "{}", stdout(&hooks));
    assert!(
        read_json(&settings)["env"]["AI_COUNCIL_API_TOKEN"] == "aic_x",
        "control: the install wrote its env block"
    );

    let out = run(&sandbox, "uninstall", None);

    assert_eq!(out.status.code(), Some(0), "{}", stdout(&out));
    assert_eq!(read_json(&settings), before, "{}", stdout(&out));
}

/// An `env` block the person had before Council keeps its own keys, and an empty one they wrote
/// themselves is not Council's to take.
#[test]
fn an_env_block_of_the_person_s_own_stays_even_empty() {
    let sandbox = Sandbox::new();
    let settings = home(&sandbox).join(".claude/settings.json");
    let before = json!({"env": {}, "hooks": {}});
    write_json(&settings, &before);

    let out = run(&sandbox, "uninstall", None);

    assert_eq!(out.status.code(), Some(0), "{}", stdout(&out));
    assert_eq!(read_json(&settings), before);
}
