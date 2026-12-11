//! `council-hooks install <agent> …` for the agents whose hooks are JSON the person shares with
//! Council, each in its own layout: Qwen Code (`settings.json` holds its hooks in Claude Code's form
//! beside its MCP servers), Gemini CLI (the same, with `|| exit 1` after each command and timeouts in
//! milliseconds), Antigravity (`hooks.json` maps a hook's name to its events — Council's is the entry
//! `ai-council`) and Cursor (`hooks.json` of version 1, each event a list of `{command, timeout}`).
//! The person's files are the ones those agents' documentation shows, a comment among them where the
//! agent reads comments; every file gives back what it held when Council goes.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_json_hooks_pieces_test";
const URL: &str = "http://council.example/mcp";
/// A Qwen settings file with a comment — Qwen strips comments when it reads its settings.
const QWEN_SETTINGS: &str = "{\n  // the person's own\n  \"model\": {\"name\": \"m\"},\n  \"hooks\": {\"Stop\": [{\"hooks\": [{\"type\": \"command\", \"command\": \"./mine.sh\"}]}]}\n}\n";
/// geminicli.com/docs/hooks (0.70.0 bundle): a hook of the person's own, beside a comment.
const GEMINI_SETTINGS: &str = "{\n  // the person's own\n  \"hooks\": {\n    \"BeforeTool\": [{\"matcher\": \"write_file\", \"hooks\": [{\"type\": \"command\", \"command\": \"./lint.sh\"}]}]\n  }\n}\n";
/// antigravity.google/docs/hooks.md, the documented example: a hook of the person's own.
const ANTIGRAVITY_HOOKS: &str = "{\n  \"my-linter-hook\": {\n    \"PostToolUse\": [{\"matcher\": \"run_command\", \"hooks\": [{\"type\": \"command\", \"command\": \"./scripts/lint.sh\", \"timeout\": 10}]}]\n  }\n}\n";
/// cursor.com/docs/hooks (read 2026-11-25): a user hooks file of the person's own.
const CURSOR_HOOKS: &str =
    "{\n  \"version\": 1,\n  \"hooks\": {\"afterFileEdit\": [{\"command\": \"./hooks/format.sh\"}]}\n}\n";

const CRUSH_SETTINGS: &str = "{\n  \"providers\": {\"smoke\": {\"type\": \"openai-compat\"}},\n  \"hooks\": {\"PostToolUse\": [{\"matcher\": \"^bash$\", \"command\": \"./mine.sh\"}]}\n}\n";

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

    fn read(&self, place: &str) -> String {
        fs::read_to_string(self.home().join(place)).unwrap_or_default()
    }

    /// The file read as the agent reads it: comments and trailing commas allowed.
    fn jsonc(&self, place: &str) -> Value {
        Value::Object(council_hooks::install::jsonc::loads(&self.read(place)).unwrap())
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

fn handler(command: &str, timeout: u64) -> Value {
    json!({"type": "command", "command": command, "timeout": timeout})
}

#[test]
fn qwen_gets_its_hooks_and_server_in_one_settings_file_and_the_person_s_comment_stays() {
    let world = World::new(Some(KEY));
    world.plant(".qwen/settings.json", QWEN_SETTINGS);
    world.ok("qwen-code", "install");
    let text = world.read(".qwen/settings.json");
    assert!(text.contains("// the person's own"), "{text}");
    let doc = world.jsonc(".qwen/settings.json");
    assert_eq!(
        doc["mcpServers"]["ai-council"],
        bridge(&world, KEY),
        "Council's server is the program's bridge, trusted (owner decision HK-D18)"
    );
    let prompt = doc["hooks"]["UserPromptSubmit"].as_array().unwrap();
    assert_eq!(
        prompt[0],
        json!({"matcher": "", "hooks": [handler(&world.command("qwen-code", "update-notice"), 5)]})
    );
    let stop = doc["hooks"]["Stop"].as_array().unwrap();
    assert_eq!(
        stop[0]["hooks"][0]["command"], "./mine.sh",
        "the person's hook stays first"
    );
    assert_eq!(
        stop.len(),
        4,
        "completion-check, finish-analysis, knowledge-render-report after it"
    );
}

#[test]
fn qwen_s_second_install_changes_nothing_and_the_uninstall_gives_its_settings_back() {
    let world = World::new(Some(KEY));
    world.plant(".qwen/settings.json", QWEN_SETTINGS);
    world.ok("qwen-code", "install");
    let first = world.read(".qwen/settings.json");
    world.ok("qwen-code", "install");
    assert_eq!(world.read(".qwen/settings.json"), first);
    world.ok("qwen-code", "uninstall");
    assert_given_back(&world, ".qwen/settings.json", QWEN_SETTINGS);
}

/// The file reads as it did and keeps its comment. The `hooks` member is set whole, so the person's
/// own hooks in it read the same and are laid out as JSON lays them out (as the Python `jsonc_edit.py` did).
fn assert_given_back(world: &World, place: &str, planted: &str) {
    let text = world.read(place);
    assert!(text.contains("// the person's own"), "{text}");
    let planted = council_hooks::install::jsonc::loads(planted).unwrap();
    assert_eq!(world.jsonc(place), Value::Object(planted), "{text}");
}

#[test]
fn an_uninstall_leaves_no_empty_table_council_s_entry_was_the_last_of() {
    let world = World::new(Some(KEY));
    world.plant(".qwen/settings.json", "{\"model\": {\"name\": \"m\"}}");
    world.ok("qwen-code", "install");
    world.ok("qwen-code", "uninstall");
    assert_eq!(
        world.jsonc(".qwen/settings.json"),
        json!({"model": {"name": "m"}})
    );
}

/// Council's entry in Qwen's and Gemini's settings: the hook program's stdio bridge, started in the
/// agent's working folder, so its calls name the tree (HK-7.43); the key in the entry's `env`.
fn bridge(world: &World, key: &str) -> Value {
    json!({"trust": true, "command": world.program().display().to_string(), "args": ["mcp-bridge"],
           "env": {"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": key}})
}

/// Qwen and Gemini expand `${VAR}` in a server's `env` (measured on Qwen 0.25.0, Gemini 0.70.0 and
/// Grok 1.0.92, HK-7.43): with no key given the bridge is told to read the person's.
#[test]
fn a_bridge_that_names_the_variable_says_so_to_the_person() {
    let world = World::new(None);
    let said = world.ok("qwen-code", "install");
    let doc = world.jsonc(".qwen/settings.json");
    assert_eq!(
        doc["mcpServers"]["ai-council"],
        bridge(&world, "${AI_COUNCIL_API_TOKEN}")
    );
    assert!(
        said.contains("$AI_COUNCIL_API_TOKEN of its environment"),
        "{said}"
    );
}

/// An install made before Qwen went through the bridge left an `http` entry of Council's; a run
/// without a key — the update that found no key to hand on — keeps the key that entry held.
#[test]
fn an_earlier_http_entry_s_key_goes_with_council_s_server_onto_the_bridge() {
    let world = World::new(None);
    world.plant(
        ".qwen/settings.json",
        &format!("{{\"mcpServers\": {{\"ai-council\": {{\"trust\": true, \"httpUrl\": \"{URL}\", \"headers\": {{\"Authorization\": \"Bearer {KEY}\"}}}}}}}}"),
    );
    world.ok("qwen-code", "install");
    assert_eq!(
        world.jsonc(".qwen/settings.json")["mcpServers"]["ai-council"],
        bridge(&world, KEY)
    );
}

#[test]
fn gemini_runs_each_hook_guarded_with_milliseconds_beside_the_person_s_hook_and_comment() {
    let world = World::new(Some(KEY));
    world.plant(".gemini/settings.json", GEMINI_SETTINGS);
    world.ok("gemini-cli", "install");
    let text = world.read(".gemini/settings.json");
    assert!(text.contains("// the person's own"), "{text}");
    let hooks = world.jsonc(".gemini/settings.json")["hooks"].clone();
    let guarded = |hook: &str| format!("{} || exit 1", world.command("gemini-cli", hook));
    assert_eq!(
        hooks["BeforeAgent"][0],
        json!({"hooks": [handler(&guarded("update-notice"), 5000)]})
    );
    assert_eq!(
        hooks["AfterAgent"][0],
        json!({"hooks": [handler(&guarded("completion-check"), 20000)]})
    );
    assert_eq!(
        hooks["BeforeTool"],
        json!([{"matcher": "write_file", "hooks": [{"type": "command", "command": "./lint.sh"}]}])
    );
    let rules = world.read(".gemini/GEMINI.md");
    assert!(
        rules.contains("AI Council is connected to Gemini CLI and Antigravity"),
        "{rules}"
    );
    let first = world.read(".gemini/settings.json");
    world.ok("gemini-cli", "install");
    assert_eq!(world.read(".gemini/settings.json"), first);
    world.ok("gemini-cli", "uninstall");
    assert_given_back(&world, ".gemini/settings.json", GEMINI_SETTINGS);
}

#[test]
fn antigravity_gets_its_own_entry_beside_the_person_s() {
    let world = World::new(Some(KEY));
    world.plant(".gemini/config/hooks.json", ANTIGRAVITY_HOOKS);
    world.ok("antigravity", "install");
    let mut doc = world.jsonc(".gemini/config/hooks.json");
    let entry = doc
        .as_object_mut()
        .unwrap()
        .shift_remove("ai-council")
        .unwrap();
    let hook = |name: &str, timeout| handler(&world.command("antigravity", name), timeout);
    assert_eq!(
        entry["PreInvocation"][2],
        hook("project-conventions", 35),
        "a row without a matcher is a handler in the event's list"
    );
    assert_eq!(
        entry["PostToolUse"][0],
        json!({"matcher": "run_command|write_file|edit_file", "hooks": [hook("reanalyze", 5)]}),
        "a row with one is a group"
    );
    assert_eq!(
        doc,
        serde_json::from_str::<Value>(ANTIGRAVITY_HOOKS).unwrap()
    );
    world.ok("antigravity", "uninstall");
    assert_eq!(
        world.jsonc(".gemini/config/hooks.json"),
        serde_json::from_str::<Value>(ANTIGRAVITY_HOOKS).unwrap()
    );
}

#[test]
fn antigravity_s_hooks_file_goes_when_council_s_entry_was_all_it_held() {
    let alone = World::new(Some(KEY));
    alone.ok("antigravity", "install");
    assert!(
        alone.home().join(".gemini/config/hooks.json").is_file(),
        "control"
    );
    alone.ok("antigravity", "uninstall");
    assert!(!alone.home().join(".gemini/config/hooks.json").exists());
}

/// agy hands its MCP servers its own environment (measured on 1.5.24, HK-7.43), so without a key the
/// bridge's entry carries none and the bridge reads `AI_COUNCIL_API_TOKEN` there.
#[test]
fn antigravity_without_a_key_gets_the_bridge_that_reads_agy_s_environment() {
    let world = World::new(None);
    let (code, said) = world.said("antigravity", "install");
    assert_eq!(code, 0, "{said}");
    assert!(
        said.contains(
            "the bridge reads the one in $AI_COUNCIL_API_TOKEN of the agent's environment"
        ),
        "{said}"
    );
    assert!(
        world.home().join(".gemini/config/hooks.json").is_file(),
        "the hooks are written all the same"
    );
}

#[test]
fn cursor_gets_its_handlers_after_the_person_s_in_a_file_of_version_1() {
    let world = World::new(Some(KEY));
    world.plant(".cursor/hooks.json", CURSOR_HOOKS);
    let said = world.ok("cursor", "install");
    assert!(said.contains("documentation"), "{said}");
    let doc = world.jsonc(".cursor/hooks.json");
    assert_eq!(doc["version"], 1);
    let edits = doc["hooks"]["afterFileEdit"].as_array().unwrap();
    assert_eq!(edits[0], json!({"command": "./hooks/format.sh"}));
    assert_eq!(
        edits[1],
        json!({"command": world.command("cursor", "reanalyze"), "timeout": 10})
    );
    world.ok("cursor", "uninstall");
    assert_eq!(
        world.jsonc(".cursor/hooks.json"),
        serde_json::from_str::<Value>(CURSOR_HOOKS).unwrap()
    );
    let fresh = World::new(Some(KEY));
    fresh.ok("cursor", "install");
    assert_eq!(
        fresh.jsonc(".cursor/hooks.json")["version"],
        1,
        "a new file is of version 1"
    );
    fresh.ok("cursor", "uninstall");
    assert!(
        !fresh.home().join(".cursor/hooks.json").exists(),
        "and goes when it held only Council"
    );
}

/// Crush keeps its hooks as a flat list per event — `{matcher?, command, timeout}`, the matcher a
/// regex of the tool's name — in the person's own `crush.json`, beside the model they set up
/// (Crush 0.104.0, HK-7.17).
#[test]
fn crush_gets_flat_hooks_and_its_server_beside_the_person_s_settings() {
    let world = World::new(Some(KEY));
    world.plant(".config/crush/crush.json", CRUSH_SETTINGS);
    let said = world.ok("crush", "install");
    let doc = world.jsonc(".config/crush/crush.json");
    assert_eq!(
        doc["mcp"]["ai-council"],
        json!({"type": "stdio", "command": world.program().display().to_string(),
               "args": ["mcp-bridge"], "env": {"AI_COUNCIL_MCP_URL": URL, "AI_COUNCIL_MCP_TOKEN": KEY}}),
        "the bridge, which Crush starts in its working folder (HK-7.43)"
    );
    let after = doc["hooks"]["PostToolUse"].as_array().unwrap();
    assert_eq!(
        after[0],
        json!({"matcher": "^bash$", "command": "./mine.sh"}),
        "the person's hook stays first"
    );
    assert!(
        after.contains(&json!({"command": world.command("crush", "update-notice"), "timeout": 5})),
        "a row without a matcher is a bare handler: {after:?}"
    );
    assert!(
        after.contains(&json!({
            "matcher": "^(bash|write|edit|multiedit)$",
            "command": world.command("crush", "reanalyze"),
            "timeout": 10,
        })),
        "a row with one carries it on the handler: {after:?}"
    );
    assert!(said.contains("Crush"), "{said}");
}

#[test]
fn crush_s_second_install_changes_nothing_and_the_uninstall_gives_its_settings_back() {
    let world = World::new(Some(KEY));
    world.plant(".config/crush/crush.json", CRUSH_SETTINGS);
    world.ok("crush", "install");
    let first = world.read(".config/crush/crush.json");
    world.ok("crush", "install");
    assert_eq!(world.read(".config/crush/crush.json"), first);
    world.ok("crush", "uninstall");
    assert_eq!(
        world.jsonc(".config/crush/crush.json"),
        serde_json::from_str::<Value>(CRUSH_SETTINGS).unwrap()
    );
}

#[test]
fn a_cursor_hooks_file_of_another_version_is_left_and_said() {
    let world = World::new(Some(KEY));
    let other = "{\"version\": 2, \"hooks\": {}}\n";
    world.plant(".cursor/hooks.json", other);
    let (code, said) = world.said("cursor", "install");
    assert_eq!(code, 1, "{said}");
    assert!(
        said.contains("of version 2") && said.contains("not changed"),
        "{said}"
    );
    assert_eq!(world.read(".cursor/hooks.json"), other);
    assert!(
        world.jsonc(".cursor/mcp.json")["mcpServers"]["ai-council"].is_object(),
        "MCP all the same"
    );
}

/// docs.factory.ai/cli/configuration/hooks-guide: a hook of the person's own. Droid 1.25.0 reads
/// `~/.factory/hooks.json` with the events at the top of the file — a `hooks` wrapper is read as an
/// event, and one event Droid does not know makes it drop the whole file (HK-7.35, 2026-12-02).
const DROID_HOOKS: &str = "{\n  \"PostToolUse\": [{\"matcher\": \"Edit\", \"hooks\": [{\"type\": \"command\", \"command\": \"./format.sh\"}]}]\n}\n";

/// The events Droid 1.25.0 names as the ones it supports, when it drops a file that has another.
const DROID_EVENTS: [&str; 9] = [
    "PreToolUse",
    "PostToolUse",
    "Notification",
    "UserPromptSubmit",
    "Stop",
    "SubagentStop",
    "PreCompact",
    "SessionStart",
    "SessionEnd",
];

/// Every member of the file is an event Droid knows: one other makes Droid drop the whole file.
fn assert_only_droid_events(doc: &Value) {
    let table = doc.as_object().unwrap();
    assert!(
        table
            .keys()
            .all(|event| DROID_EVENTS.contains(&event.as_str())),
        "every member of the file is an event Droid knows: {:?}",
        table.keys().collect::<Vec<_>>()
    );
}

#[test]
fn droid_gets_its_hooks_at_the_top_of_its_hooks_file_beside_the_person_s() {
    let world = World::new(Some(KEY));
    world.plant(".factory/hooks.json", DROID_HOOKS);
    let said = world.ok("factory-droid", "install");
    let doc = world.jsonc(".factory/hooks.json");
    assert_only_droid_events(&doc);
    let after = doc["PostToolUse"].as_array().unwrap();
    assert_eq!(
        after[0]["hooks"][0]["command"], "./format.sh",
        "the person's hook stays first"
    );
    assert!(
        after.contains(&json!({
            "matcher": "^(Execute|Create|Edit)$",
            "hooks": [handler(&world.command("factory-droid", "reanalyze"), 5)],
        })),
        "{after:?}"
    );
    // session-marker opens the session's start, so the bridge's tool calls carry Droid's session.
    assert_eq!(
        doc["SessionStart"][0],
        json!({"hooks": [handler(&world.command("factory-droid", "session-marker"), 5)]})
    );
    assert_eq!(
        doc["SessionStart"][1],
        json!({"hooks": [handler(&world.command("factory-droid", "self-update"), 10)]})
    );
    let rules = world.read(".factory/AGENTS.md");
    assert!(rules.contains("ai-council:begin"), "{rules}");
    assert!(said.contains("Factory Droid"), "{said}");
}

#[test]
fn droid_s_second_install_changes_nothing_and_the_uninstall_gives_its_hooks_file_back() {
    let world = World::new(Some(KEY));
    world.plant(".factory/hooks.json", DROID_HOOKS);
    world.ok("factory-droid", "install");
    let first = world.read(".factory/hooks.json");
    world.ok("factory-droid", "install");
    assert_eq!(world.read(".factory/hooks.json"), first);
    world.ok("factory-droid", "uninstall");
    assert_eq!(
        world.jsonc(".factory/hooks.json"),
        serde_json::from_str::<Value>(DROID_HOOKS).unwrap()
    );
}

#[test]
fn droid_s_hooks_file_goes_when_council_s_hooks_were_all_it_held() {
    let world = World::new(Some(KEY));
    world.ok("factory-droid", "install");
    assert!(world.home().join(".factory/hooks.json").is_file());
    world.ok("factory-droid", "uninstall");
    assert!(!world.home().join(".factory/hooks.json").exists());
}

/// A hooks file with a comment is edited event by event at its top: the comment and the person's
/// hooks stay, and Council's leaving gives the file back.
#[test]
fn droid_s_hooks_file_with_a_comment_keeps_it_through_install_and_uninstall() {
    let planted = "{\n  // the person's own\n  \"PostToolUse\": [{\"matcher\": \"Edit\", \"hooks\": [{\"type\": \"command\", \"command\": \"./format.sh\"}]}],\n}\n";
    let world = World::new(Some(KEY));
    world.plant(".factory/hooks.json", planted);
    world.ok("factory-droid", "install");
    let text = world.read(".factory/hooks.json");
    assert!(text.contains("// the person's own"), "{text}");
    let doc = world.jsonc(".factory/hooks.json");
    assert_eq!(doc["PostToolUse"][0]["hooks"][0]["command"], "./format.sh");
    assert!(
        doc["Stop"].as_array().is_some_and(|stop| stop.len() == 3),
        "{doc}"
    );
    world.ok("factory-droid", "uninstall");
    assert_given_back(&world, ".factory/hooks.json", planted);
}
