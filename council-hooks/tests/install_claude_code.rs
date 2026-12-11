//! `council-hooks install claude-code hooks`: Council's hook registrations in Claude Code's
//! `settings.json`, reconciled with what an earlier install or a person left there, and the `env`
//! block the hooks authenticate with. Each case reads the FILE back, not the program's words: an
//! installer once printed `[fix] removed …` and left the file byte-identical
//! (knowledge/decision/1353d2e86a5e4523addf43e51e558dac).

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Output;

use serde_json::{json, Value};

use support::{stdout, Sandbox};

const TABLE: &str = include_str!("../hook-registrations.json");

type Registered = (String, String, String, Vec<String>);

struct Install {
    sandbox: Sandbox,
}

impl Install {
    /// A sandbox whose `claude` answers `version`, with the program where an install puts it.
    fn new(version: &str) -> Self {
        let mut sandbox = Sandbox::new();
        let bin = sandbox.path().join("bin");
        fs::create_dir_all(&bin).unwrap();
        fake_claude(&bin, &format!("echo '{version} (Claude Code)'"));
        sandbox.set("PATH", &format!("{}:/usr/bin:/bin", bin.display()));
        let program = program_path(&sandbox);
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        support::copy_program(&program);
        Self { sandbox }
    }

    fn root(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME")).join(".claude/hooks")
    }

    fn program(&self) -> String {
        program_path(&self.sandbox).display().to_string()
    }

    fn settings(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME")).join(".claude/settings.json")
    }

    fn write(&self, doc: &Value) {
        let path = self.settings();
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, serde_json::to_string_pretty(doc).unwrap()).unwrap();
    }

    fn read(&self) -> Value {
        serde_json::from_str(&fs::read_to_string(self.settings()).unwrap()).unwrap()
    }

    fn run(&self) -> Output {
        self.sandbox.program(&[
            "install",
            "claude-code",
            "hooks",
            "--mcp-url",
            "http://council.test/mcp",
        ])
    }

    fn ok(&self) -> String {
        let out = self.run();
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{said}");
        said
    }

    /// Where this install registered `hook`: (event, matcher) per registration.
    fn ours(&self, hook: &str) -> Vec<(String, String)> {
        let program = self.program();
        registered(&self.read())
            .into_iter()
            .filter(|(_, _, command, args)| {
                command == &program && args.last().map(String::as_str) == Some(hook)
            })
            .map(|(event, matcher, _, _)| (event, matcher))
            .collect()
    }
}

fn fake_claude(bin: &Path, body: &str) {
    support::write_executable(&bin.join("claude"), &format!("#!/bin/sh\n{body}\n"));
}

fn program_path(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("HOME")).join(".claude/hooks/ai-council-bin/council-hooks")
}

fn rows() -> Vec<Value> {
    let table: Value = serde_json::from_str(TABLE).unwrap();
    table["claude-code"].as_array().unwrap().clone()
}

fn row_of(hook: &str, event: &str) -> Value {
    rows()
        .into_iter()
        .find(|row| row["hook"] == hook && row["event"] == event)
        .unwrap()
}

fn strings(value: &Value) -> Vec<String> {
    value.as_array().map_or_else(Vec::new, |a| {
        a.iter().map(|v| v.as_str().unwrap().to_owned()).collect()
    })
}

/// Every registration in the file as (event, matcher, command, args).
fn registered(doc: &Value) -> Vec<Registered> {
    let mut out = Vec::new();
    let Some(events) = doc["hooks"].as_object() else {
        return out;
    };
    for (event, groups) in events {
        for group in groups.as_array().unwrap() {
            let matcher = group["matcher"].as_str().unwrap_or_default().to_owned();
            for hook in group["hooks"].as_array().unwrap() {
                let command = hook["command"].as_str().unwrap().to_owned();
                out.push((
                    event.clone(),
                    matcher.clone(),
                    command,
                    strings(&hook["args"]),
                ));
            }
        }
    }
    out
}

fn command_lines(doc: &Value) -> Vec<String> {
    registered(doc)
        .into_iter()
        .map(|(_, _, command, args)| [vec![command], args].concat().join(" "))
        .collect()
}

#[test]
fn every_row_of_the_table_lands_once_without_a_shell() {
    let install = Install::new("2.1.332");
    install.ok();
    let found = registered(&install.read());
    assert_eq!(found.len(), rows().len(), "{found:?}");
    for row in rows() {
        let hook = row["hook"].as_str().unwrap().to_owned();
        let want = (
            row["event"].as_str().unwrap().to_owned(),
            row["matcher"].as_str().unwrap().to_owned(),
            install.program(),
            vec!["--agent".to_owned(), "claude-code".to_owned(), hook],
        );
        assert!(found.contains(&want), "{want:?} not in {found:?}");
    }
    let first = &install.read()["hooks"]["SessionStart"][0]["hooks"][0];
    assert_eq!(first["type"], "command");
    assert_eq!(first["timeout"], rows()[0]["timeout"]);
    let detached = row_of("self-update", "SessionStart");
    assert_eq!(detached["async"], true);
}

#[test]
fn installing_twice_changes_nothing() {
    let install = Install::new("2.1.332");
    install.write(
        &json!({"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"Stop": [
        {"matcher": "", "hooks": [{"type": "command", "command": "/opt/other/stop.sh"}]}]}}),
    );
    install.ok();
    let once = fs::read(install.settings()).unwrap();
    let said = install.ok();
    assert_eq!(fs::read(install.settings()).unwrap(), once);
    let current = format!("0 added, 0 upgraded, {} already current", rows().len());
    assert!(said.contains(&current), "{said}");
    assert_eq!(install.read()["permissions"]["allow"][0], "Bash(ls)");
}

#[test]
fn a_changed_matcher_replaces_rather_than_accumulates_and_a_neighbour_stays() {
    let install = Install::new("2.1.332");
    install.ok();
    let mut doc = install.read();
    let row = row_of("kb-gate", "PreToolUse");
    let groups = doc["hooks"]["PreToolUse"].as_array_mut().unwrap();
    let group = groups
        .iter_mut()
        .find(|g| g["matcher"] == row["matcher"])
        .unwrap();
    group["matcher"] = json!("Read|Grep");
    let theirs = json!({"type": "command", "command": "/opt/other/gate.sh"});
    group["hooks"].as_array_mut().unwrap().push(theirs);
    install.write(&doc);
    install.ok();
    let matcher = row["matcher"].as_str().unwrap().to_owned();
    assert_eq!(
        install.ours("kb-gate"),
        vec![("PreToolUse".to_owned(), matcher)]
    );
    let others: Vec<(String, String)> = registered(&install.read())
        .into_iter()
        .filter(|(_, _, command, _)| command == "/opt/other/gate.sh")
        .map(|(event, matcher, _, _)| (event, matcher))
        .collect();
    assert_eq!(others, [("PreToolUse".into(), "Read|Grep".into())]);
}

#[test]
fn duplicates_an_earlier_install_left_are_collapsed_into_one_and_said() {
    let install = Install::new("2.1.332");
    let twice = json!({"type": "command", "command": install.program(),
        "args": ["--agent", "claude-code", "kb-gate"]});
    install.write(&json!({"hooks": {"PreToolUse": [
        {"matcher": "Read", "hooks": [twice.clone()]},
        {"matcher": "Bash", "hooks": [twice]}]}}));
    let said = install.ok();
    assert_eq!(install.ours("kb-gate").len(), 1);
    let fix = "[fix] council-hooks kb-gate: 2 registrations on PreToolUse collapsed into one";
    assert!(said.contains(fix), "{said}");
}

#[test]
fn an_old_form_is_rewritten_a_shell_line_and_one_naming_no_agent() {
    let install = Install::new("2.1.332");
    let program = install.program();
    install.write(&json!({"hooks": {"UserPromptSubmit": [{"matcher": "", "hooks": [
        {"type": "command", "command": format!("{program} --agent claude-code update-notice"), "timeout": 5},
        {"type": "command", "command": format!("{program} doc-reminder"), "timeout": 5}]}]}}));
    install.ok();
    let lines = command_lines(&install.read());
    for hook in ["update-notice", "doc-reminder"] {
        let found: Vec<&String> = lines.iter().filter(|line| line.ends_with(hook)).collect();
        assert_eq!(
            found,
            vec![&format!("{program} --agent claude-code {hook}")],
            "{hook}"
        );
        assert_eq!(
            install.ours(hook).len(),
            1,
            "{hook} is not in the command + args form"
        );
    }
}

#[test]
fn a_hook_the_program_no_longer_carries_and_a_retired_script_of_ours_go_from_the_file() {
    let install = Install::new("2.1.332");
    let root = install.root();
    let kept = root.join("ai-council-conventions/context.sh");
    let gone = root
        .join("ai-council-conventions/gone.sh")
        .display()
        .to_string();
    fs::create_dir_all(kept.parent().unwrap()).unwrap();
    fs::write(&kept, "#!/bin/bash\n").unwrap();
    install.write(&json!({"hooks": {
        "PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": install.program(),
             "args": ["--agent", "claude-code", "retired-hook"]},
            {"type": "command", "command": kept.display().to_string()},
            {"type": "command", "command": gone.clone()}]}],
        "Notification": [{"matcher": "", "hooks": [{"type": "command", "command": gone}]}]}}));
    let said = install.ok();
    let lines = command_lines(&install.read()).join("\n");
    for left in ["retired-hook", "context.sh", "gone.sh"] {
        assert!(!lines.contains(left), "{left} left: {lines}");
    }
    // An emptied group goes; the event is left as an empty list, as the bash installer left it.
    assert_eq!(install.read()["hooks"]["Notification"], json!([]));
    for line in [
        "removed council-hooks retired-hook — the hook program no longer has it",
        "removed context.sh — this installer no longer registers it",
        "Notification: removed gone.sh — no such file",
    ] {
        assert!(said.contains(line), "{line} not in: {said}");
    }
}

#[test]
fn a_hook_moved_to_another_event_runs_only_where_the_table_puts_it() {
    let install = Install::new("2.1.332");
    install.write(
        &json!({"hooks": {"PostToolUse": [{"matcher": "Read", "hooks": [
        {"type": "command", "command": install.program(),
         "args": ["--agent", "claude-code", "context"]}]}]}}),
    );
    let said = install.ok();
    let events: Vec<String> = install
        .ours("context")
        .into_iter()
        .map(|(e, _)| e)
        .collect();
    assert_eq!(events, vec!["PreToolUse"]);
    let line = "PostToolUse: removed council-hooks context — it is registered on PreToolUse now";
    assert!(said.contains(line), "{said}");
}

#[test]
fn a_registration_outside_council_s_tree_is_never_touched_whatever_its_name() {
    let install = Install::new("2.1.332");
    let theirs = json!({"type": "command",
        "command": "/opt/elsewhere/ai-council-conventions/missing.sh"});
    install.write(&json!({"hooks": {"Stop": [{"matcher": "", "hooks": [theirs.clone()]}]}}));
    install.ok();
    let stop = install.read()["hooks"]["Stop"].clone();
    let groups = stop.as_array().unwrap();
    assert!(
        groups
            .iter()
            .any(|g| g["hooks"].as_array().unwrap().contains(&theirs)),
        "{stop}"
    );
}

#[test]
fn two_groups_of_another_installer_sharing_a_matcher_are_named_and_left() {
    let install = Install::new("2.1.332");
    let group = |name: &str| {
        json!({"matcher": "Edit", "hooks": [
        {"type": "command", "command": format!("/opt/other/{name}.sh")}]})
    };
    install.write(&json!({"hooks": {"Notification": [group("one"), group("two")]}}));
    let said = install.ok();
    assert!(
        said.contains("[warn] Notification: 2 groups share the matcher Edit."),
        "{said}"
    );
    assert!(said.contains("Duplicated across groups: two.sh"), "{said}");
    assert_eq!(
        install.read()["hooks"]["Notification"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
}

#[test]
fn the_env_block_carries_the_council_the_key_and_the_mcp_endpoint() {
    let mut install = Install::new("2.1.332");
    install
        .sandbox
        .set("AI_COUNCIL_URL", "https://council.example/");
    install.sandbox.set("AI_COUNCIL_API_TOKEN", " aic_secret ");
    install.write(&json!({"env": {"OTHER": "1"}}));
    let said = install.ok();
    let env = &install.read()["env"];
    assert_eq!(env["AI_COUNCIL_URL"], "https://council.example");
    assert_eq!(env["AI_COUNCIL_API_TOKEN"], "aic_secret");
    assert_eq!(env["AI_COUNCIL_MCP_URL"], "http://council.test/mcp");
    assert_eq!(env["OTHER"], "1");
    let line =
        "[ok] env: wrote AI_COUNCIL_URL, AI_COUNCIL_MCP_URL, AI_COUNCIL_API_TOKEN to settings.json";
    assert!(said.contains(line), "{said}");
}

#[test]
fn a_local_install_leaves_the_env_block_alone_unless_an_endpoint_was_given() {
    let mut install = Install::new("2.1.332");
    install.ok();
    assert!(install.read().get("env").is_none());
    install
        .sandbox
        .set("AI_COUNCIL_MCP_URL", "http://elsewhere/mcp");
    install.ok();
    assert_eq!(
        install.read()["env"],
        json!({"AI_COUNCIL_MCP_URL": "http://council.test/mcp"})
    );
}

#[test]
fn a_claude_code_older_than_the_registry_s_minimum_gets_no_hook_and_the_level_is_refused() {
    let mut install = Install::new("2.1.100");
    let outcomes = install.sandbox.path().join("outcomes.tsv");
    install
        .sandbox
        .set("AC_LEVEL_OUTCOMES", &outcomes.display().to_string());
    let said = install.ok();
    assert!(registered(&install.read()).is_empty());
    assert!(
        said.contains("Claude Code 2.1.100 is older than 2.1.139"),
        "{said}"
    );
    let line = fs::read_to_string(&outcomes).unwrap();
    let refused = "claude-code\thooks\trefused\tClaude Code 2.1.100 is older than 2.1.139";
    assert!(line.starts_with(refused), "{line}");
}

#[test]
fn a_current_claude_code_gets_the_level_and_one_that_cannot_be_asked_is_named() {
    let mut install = Install::new("2.1.139");
    let outcomes = install.sandbox.path().join("outcomes.tsv");
    install
        .sandbox
        .set("AC_LEVEL_OUTCOMES", &outcomes.display().to_string());
    install.ok();
    let line = fs::read_to_string(&outcomes).unwrap();
    let settings = install.settings().display().to_string();
    assert_eq!(line, format!("claude-code\thooks\tok\t{settings}\n"));

    let nowhere = install.sandbox.path().join("empty-bin");
    fs::create_dir_all(&nowhere).unwrap();
    install.sandbox.set("PATH", &nowhere.display().to_string());
    let said = install.ok();
    let warn = "claude is not on PATH: the Claude Code version was not checked";
    assert!(said.contains(warn), "{said}");
    assert_eq!(registered(&install.read()).len(), rows().len());
}

#[test]
fn a_version_it_cannot_read_is_named_and_the_hooks_still_land() {
    let install = Install::new("2.1.332");
    fake_claude(
        &install.sandbox.path().join("bin"),
        "echo 'unexpected words'",
    );
    let said = install.ok();
    let warn =
        "'claude --version' answered 'unexpected words': the Claude Code version was not checked";
    assert!(said.contains(warn), "{said}");
    assert_eq!(registered(&install.read()).len(), rows().len());
}

#[test]
fn a_settings_file_that_is_not_json_is_refused_and_left_as_it_was() {
    let install = Install::new("2.1.332");
    fs::create_dir_all(install.settings().parent().unwrap()).unwrap();
    fs::write(install.settings(), "{ not json").unwrap();
    let out = install.run();
    assert_eq!(out.status.code(), Some(1));
    assert_eq!(
        fs::read_to_string(install.settings()).unwrap(),
        "{ not json"
    );
}

#[test]
fn claude_config_dir_is_where_the_settings_go_when_it_is_set() {
    let mut install = Install::new("2.1.332");
    let dir = install.sandbox.path().join("claude-config");
    install
        .sandbox
        .set("CLAUDE_CONFIG_DIR", &dir.display().to_string());
    install.ok();
    assert!(dir.join("settings.json").is_file());
    assert!(!install.settings().exists());
}

#[test]
fn the_table_names_each_hook_once_per_event_and_only_hooks_the_program_carries() {
    let mut seen = std::collections::BTreeSet::new();
    let described: Value =
        serde_json::from_str(&stdout(&Sandbox::new().program(&["describe"]))).unwrap();
    let hooks = described["hooks"].as_array().unwrap();
    let carried: Vec<&Value> = hooks.iter().map(|hook| &hook["name"]).collect();
    for row in rows() {
        let key = (row["event"].to_string(), row["hook"].to_string());
        assert!(seen.insert(key.clone()), "{key:?} twice");
        assert!(
            carried.contains(&&row["hook"]),
            "{key:?} is not the program's"
        );
    }
}

#[test]
fn without_the_program_in_place_its_hooks_are_named_and_not_registered() {
    let install = Install::new("2.1.332");
    fs::remove_file(program_path(&install.sandbox)).unwrap();
    let said = install.ok();
    assert!(registered(&install.read()).is_empty());
    let warn = "[warn] not registered on this machine, they run on the hook program: council-hooks cleanup-dedup";
    assert!(said.contains(warn), "{said}");
    assert!(said.contains("(there is no "), "{said}");
}
