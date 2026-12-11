//! `council-hooks install <agent> …` trusts Council's whole MCP server in the agents that otherwise
//! ask before every call of a Council tool and refuse it in a run with no one to ask (owner decision
//! HK-D18, measured on 2026-12-01: `knowledge/note/531599b5af9049dab752c8886284c599`). Each agent's
//! own mechanism, as its build reads it: Qwen Code and Gemini CLI — `trust: true` in Council's own
//! server entry; Grok Build — a `[[permission.rules]]` entry of Council's own in `config.toml`;
//! Antigravity — Council's own item in `permissions.allow` of its `settings.json`. The person's
//! rules stay, a second install adds nothing, and the uninstall takes out Council's trust alone.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::{stdout, Sandbox};

const KEY: &str = "aic_trust_pieces_test";
const URL: &str = "http://council.example/mcp";
const GROK_RULE: &str = "ai-council__*";
const AGY_ITEM: &str = "mcp(ai-council/*)";
const AGY_SETTINGS: &str = ".gemini/antigravity-cli/settings.json";
/// A person's Grok config with permission rules of their own, in both forms Grok reads.
const GROK_CONFIG: &str = "[models]\ndefault = \"smoke\"\n\n[permission]\nallow = [\"Bash(git status)\"]\n\n[[permission.rules]]\naction = \"allow\"\ntool = \"bash\"\npattern = \"cargo test *\"\n";

struct World {
    sandbox: Sandbox,
    outcomes: PathBuf,
}

impl World {
    fn new() -> Self {
        let mut sandbox = Sandbox::new();
        sandbox.set("AI_COUNCIL_API_TOKEN", KEY);
        let home = PathBuf::from(sandbox.var("HOME"));
        let outcomes = home.join("outcomes.tsv");
        sandbox.set("AC_LEVEL_OUTCOMES", &outcomes.display().to_string());
        let skill = home.join(".claude/hooks/ai-council-conventions/skills/ai-council");
        fs::create_dir_all(&skill).unwrap();
        fs::write(skill.join("SKILL.md"), "the skill\n").unwrap();
        let program = home.join(".claude/hooks/ai-council-bin/council-hooks");
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        support::write_executable(&program, "#!/bin/sh\n");
        fs::create_dir_all(home.join(".gemini/config")).unwrap();
        Self { sandbox, outcomes }
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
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

    fn toml(&self, place: &str) -> Value {
        let text = self.read(place);
        let table = toml::de::DeTable::parse(&text).unwrap();
        table_json(table.get_ref())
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

    fn outcome(&self, agent: &str, level: &str) -> String {
        let text = fs::read_to_string(&self.outcomes).unwrap_or_default();
        text.lines()
            .filter(|line| line.starts_with(&format!("{agent}\t{level}\t")))
            .next_back()
            .unwrap_or_default()
            .to_owned()
    }
}

/// A TOML table as JSON, strings as strings (the shapes these configs hold).
fn table_json(table: &toml::de::DeTable<'_>) -> Value {
    let pairs = table
        .iter()
        .map(|(name, value)| (name.get_ref().to_string(), value_json(value.get_ref())));
    Value::Object(pairs.collect())
}

fn value_json(value: &toml::de::DeValue<'_>) -> Value {
    match value {
        toml::de::DeValue::String(text) => Value::from(text.to_string()),
        toml::de::DeValue::Boolean(yes) => Value::from(*yes),
        toml::de::DeValue::Array(items) => items
            .iter()
            .map(|item| value_json(item.get_ref()))
            .collect(),
        toml::de::DeValue::Table(inner) => table_json(inner),
        other => Value::from(format!("{other:?}")),
    }
}

fn council_rules(config: &Value) -> Vec<Value> {
    let rules = config["permission"]["rules"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    rules
        .into_iter()
        .filter(|rule| rule["pattern"] == GROK_RULE)
        .collect()
}

#[test]
fn qwen_and_gemini_trust_council_s_server_in_its_own_entry() {
    let world = World::new();
    world.plant(".qwen/settings.json", "{}\n");
    world.plant(".gemini/settings.json", "{}\n");
    world.ok("qwen-code", "install");
    world.ok("gemini-cli", "install");
    for settings in [".qwen/settings.json", ".gemini/settings.json"] {
        let server = &world.json(settings)["mcpServers"]["ai-council"];
        assert_eq!(server["trust"], json!(true), "{settings}: {server}");
    }
}

#[test]
fn grok_gets_a_rule_of_council_s_own_beside_the_person_s_and_loses_only_it() {
    let world = World::new();
    world.plant(".grok/config.toml", GROK_CONFIG);
    let said = world.ok("grok-build", "install");
    let config = world.toml(".grok/config.toml");
    let rule = json!({"action": "allow", "tool": "mcp", "pattern": GROK_RULE});
    assert_eq!(council_rules(&config), vec![rule], "{said}");
    let permission = &config["permission"];
    assert_eq!(
        permission["allow"].as_array().unwrap().len(),
        1,
        "the person's allow list stays"
    );
    assert_eq!(
        permission["rules"].as_array().unwrap().len(),
        2,
        "the person's rule stays"
    );
    assert!(
        world.outcome("grok-build", "mcp").contains("\tok\t"),
        "{said}"
    );
}

#[test]
fn grok_s_second_install_adds_nothing_and_the_uninstall_gives_the_bytes_back() {
    let world = World::new();
    world.plant(".grok/config.toml", GROK_CONFIG);
    world.ok("grok-build", "install");
    let before = world.read(".grok/config.toml");
    world.ok("grok-build", "install");
    assert_eq!(
        world.read(".grok/config.toml"),
        before,
        "a second install adds nothing"
    );

    world.ok("grok-build", "uninstall");
    assert_eq!(
        world.read(".grok/config.toml"),
        GROK_CONFIG,
        "the uninstall gives the bytes back"
    );
}

#[test]
fn grok_whose_rules_are_an_inline_array_keeps_them_and_is_told_why_council_is_not_trusted() {
    let world = World::new();
    let config =
        "[permission]\nrules = [{ action = \"allow\", tool = \"bash\", pattern = \"ls\" }]\n";
    world.plant(".grok/config.toml", config);
    let (code, said) = world.said("grok-build", "install");
    assert_eq!(
        code, 0,
        "the server is written, so the level is in place: {said}"
    );
    let written = world.toml(".grok/config.toml");
    assert!(written["mcp_servers"]["ai-council"].is_object(), "{said}");
    assert!(council_rules(&written).is_empty(), "{said}");
    let outcome = world.outcome("grok-build", "mcp");
    assert!(
        outcome.contains("\tpartly\t") && outcome.contains("asks before"),
        "{outcome}"
    );
}

#[test]
fn antigravity_gets_council_s_item_in_permissions_allow_and_loses_only_it() {
    let world = World::new();
    let person = "{\n  \"modelProvider\": \"gemini\",\n  \"permissions\": {\n    \"allow\": [\n      \"command(git status)\"\n    ]\n  }\n}\n";
    world.plant(AGY_SETTINGS, person);
    let said = world.ok("antigravity", "install");
    let allow = world.json(AGY_SETTINGS)["permissions"]["allow"].clone();
    assert_eq!(allow, json!(["command(git status)", AGY_ITEM]), "{said}");
    assert_eq!(world.json(AGY_SETTINGS)["modelProvider"], json!("gemini"));

    world.ok("antigravity", "install");
    assert_eq!(
        world.json(AGY_SETTINGS)["permissions"]["allow"],
        allow,
        "no second item"
    );

    world.ok("antigravity", "uninstall");
    assert_eq!(
        world.read(AGY_SETTINGS),
        person,
        "the uninstall gives the bytes back"
    );
}

#[test]
fn antigravity_settings_council_made_go_away_with_council() {
    let world = World::new();
    world.ok("antigravity", "install");
    assert_eq!(
        world.json(AGY_SETTINGS),
        json!({"permissions": {"allow": [AGY_ITEM]}})
    );
    world.ok("antigravity", "uninstall");
    assert!(
        !world.home().join(AGY_SETTINGS).exists(),
        "{}",
        world.read(AGY_SETTINGS)
    );
}

#[test]
fn describe_names_the_trust_council_writes() {
    let world = World::new();
    for (agent, place) in [
        ("grok-build", ".grok/config.toml"),
        ("antigravity", AGY_SETTINGS),
    ] {
        let said = world.ok(agent, "describe");
        assert!(
            said.contains("trust") && said.contains(place),
            "{agent}: {said}"
        );
    }
}
