//! `council-hooks install kimi-code …`: Kimi Code CLI 2.8.1 as it was measured and read in its own code
//! (HK-7.35, part 8, 2026-12-02). Its hooks are entries of the array of tables `[[hooks]]` in
//! `config.toml` — the same file that holds the person's providers and models — each holding `event`,
//! `matcher`, `command` and `timeout` and nothing else: Kimi refuses a whole `config.toml` whose hook
//! carries another field. Kimi writes `config.toml` itself and keeps no comment, so an entry of
//! Council's that lost its mark is still Council's by the program its command runs.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use support::{stdout, Sandbox};

const KEY: &str = "aic_kimi_install_test";
const URL: &str = "http://council.example/mcp";
const CONFIG: &str = ".kimi-code/config.toml";
/// The person's settings: a provider, a model, and a Stop hook of their own, with a comment.
const SETTINGS: &str = "default_model = \"smoke\"\n\n[providers.smoke]\ntype = \"openai\"\nbase_url = \"http://127.0.0.1:9/v1\"\napi_key = \"x\"\n\n# my own hook\n[[hooks]]\nevent = \"Stop\"\ncommand = \"./mine.sh\"\n\n[models.smoke]\nprovider = \"smoke\"\nmodel = \"smoke-model\"\nmax_context_size = 128000\n";
/// The hooks the registry gives Kimi Code, in its rows' order.
const HOOKS: [(&str, &str); 24] = [
    ("SessionStart", "session-marker"),
    ("SessionStart", "self-update"),
    ("SessionStart", "agent-telemetry"),
    ("SessionStart", "cleanup-dedup"),
    ("UserPromptSubmit", "update-notice"),
    ("UserPromptSubmit", "doc-reminder"),
    ("UserPromptSubmit", "project-conventions"),
    ("UserPromptSubmit", "agent-telemetry"),
    ("PreToolUse", "deliver-to-agent"),
    ("PreToolUse", "context"),
    ("PreToolUse", "kb-gate"),
    ("PreToolUse", "recall-trigger"),
    ("PostToolUse", "knowledge-tree"),
    ("PostToolUse", "knowledge-provenance"),
    ("PostToolUse", "session-link"),
    ("PostToolUse", "kb-marker"),
    ("PostToolUse", "knowledge-read"),
    ("PostToolUse", "reanalyze"),
    ("PostToolUse", "agent-telemetry"),
    ("Stop", "completion-check"),
    ("Stop", "finish-analysis"),
    ("Stop", "knowledge-render-report"),
    ("SessionEnd", "agent-telemetry"),
    ("SessionEnd", "cleanup-dedup"),
];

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
        let program = world.program();
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        support::write_executable(&program, "#!/bin/sh\n");
        // Kimi Code is found by the state it keeps in its home.
        world.plant(".kimi-code/device_id", "d\n");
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
        let mut args = vec!["install", "kimi-code", step];
        if step == "install" {
            args.extend(["--mcp-url", URL]);
        }
        let out = self.sandbox.program(&args);
        let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
        assert_eq!(out.status.code(), Some(0), "{said}");
        said
    }

    fn command(&self, hook: &str) -> String {
        format!("{} --agent kimi-code {hook}", self.program().display())
    }

    /// The `[[hooks]]` entries of `config.toml` as a TOML reader reads them.
    fn hooks(&self) -> Vec<Value> {
        let text = self.read(CONFIG);
        let table =
            toml::de::DeTable::parse(&text).unwrap_or_else(|why| panic!("not TOML: {why}\n{text}"));
        table_json(table.get_ref())["hooks"]
            .as_array()
            .cloned()
            .unwrap_or_default()
    }

    fn council_s(&self) -> Vec<Value> {
        let ours = self.program().display().to_string();
        self.hooks()
            .into_iter()
            .filter(|entry| {
                entry["command"]
                    .as_str()
                    .is_some_and(|c| c.starts_with(&ours))
            })
            .collect()
    }
}

fn table_json(table: &toml::de::DeTable<'_>) -> Value {
    let pairs = table
        .iter()
        .map(|(name, value)| (name.get_ref().to_string(), value_json(value.get_ref())));
    Value::Object(pairs.collect())
}

fn value_json(value: &toml::de::DeValue<'_>) -> Value {
    match value {
        toml::de::DeValue::String(text) => Value::from(text.to_string()),
        toml::de::DeValue::Integer(number) => Value::from(number.as_str().parse::<u64>().unwrap()),
        toml::de::DeValue::Array(items) => items
            .iter()
            .map(|item| value_json(item.get_ref()))
            .collect(),
        toml::de::DeValue::Table(inner) => table_json(inner),
        other => Value::from(format!("{other:?}")),
    }
}

fn events_and_commands(entries: &[Value]) -> Vec<(String, String)> {
    let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
    entries
        .iter()
        .map(|entry| (text(&entry["event"]), text(&entry["command"])))
        .collect()
}

fn expected_hooks(world: &World) -> Vec<(String, String)> {
    HOOKS
        .iter()
        .map(|(event, hook)| ((*event).to_owned(), world.command(hook)))
        .collect()
}

/// Kimi refuses a hook with a field beyond these four, and a timeout outside 1–600 seconds.
fn carries_only_what_kimi_reads(entry: &Value) {
    let known = ["event", "matcher", "command", "timeout"];
    let fields = entry.as_object().unwrap().keys();
    assert!(
        fields
            .into_iter()
            .all(|field| known.contains(&field.as_str())),
        "{entry}"
    );
    let timeout = entry["timeout"].as_u64();
    assert!(timeout.is_some_and(|t| (1..=600).contains(&t)), "{entry}");
}

#[test]
fn kimi_s_hooks_join_the_person_s_in_config_toml_and_carry_nothing_kimi_refuses() {
    let world = World::new();
    world.plant(CONFIG, SETTINGS);
    let said = world.ok("install");
    assert!(said.contains("hooks registered"), "{said}");
    let text = world.read(CONFIG);
    assert!(
        text.starts_with(SETTINGS),
        "the person's bytes stay first, as they were:\n{text}"
    );
    let council = world.council_s();
    assert_eq!(events_and_commands(&council), expected_hooks(&world));
    council.iter().for_each(carries_only_what_kimi_reads);
    assert_eq!(
        hook_named(&council, "reanalyze")["matcher"],
        "^(Bash|Write|Edit)$",
        "reanalyze runs after a file is written, by a write tool or a shell command"
    );
    assert!(
        council[0].get("matcher").is_none(),
        "a row without a matcher writes none"
    );
    let person_s: Vec<Value> = world
        .hooks()
        .into_iter()
        .filter(|e| e["command"] == "./mine.sh")
        .collect();
    assert_eq!(person_s.len(), 1);
}

#[test]
fn a_second_kimi_install_changes_nothing_and_the_uninstall_gives_back_the_bytes() {
    let world = World::new();
    world.plant(CONFIG, SETTINGS);
    world.ok("install");
    let first = world.read(CONFIG);
    let again = world.ok("install");
    assert!(again.contains("already in place"), "{again}");
    assert_eq!(world.read(CONFIG), first);
    world.ok("uninstall");
    assert_eq!(world.read(CONFIG), SETTINGS);
}

/// Kimi writes `config.toml` itself and keeps no comment: an entry of Council's that lost its mark is
/// still Council's, and a second install does not write it twice.
#[test]
fn council_s_hooks_are_known_after_kimi_rewrote_the_file_without_comments() {
    let world = World::new();
    world.plant(CONFIG, SETTINGS);
    world.ok("install");
    let unmarked: String = world
        .read(CONFIG)
        .lines()
        .filter(|line| !line.starts_with('#'))
        .map(|line| format!("{line}\n"))
        .collect();
    world.plant(CONFIG, &unmarked);
    world.ok("install");
    assert_eq!(
        world.council_s().len(),
        HOOKS.len(),
        "{}",
        world.read(CONFIG)
    );
    world.ok("uninstall");
    assert!(world.council_s().is_empty(), "{}", world.read(CONFIG));
    let left = world.hooks();
    assert_eq!(left.len(), 1, "the person's hook stays: {left:?}");
    assert_eq!(left[0]["command"], "./mine.sh");
}

/// Without a `config.toml`, Council's hooks are the whole file, and the uninstall takes the file out.
#[test]
fn a_config_toml_council_alone_wrote_goes_with_the_uninstall() {
    let world = World::new();
    world.ok("install");
    assert_eq!(world.council_s().len(), HOOKS.len());
    world.ok("uninstall");
    assert!(!world.home().join(CONFIG).exists());
}

/// A `config.toml` that does not read as TOML is the person's to mend; Council leaves it as it is.
#[test]
fn a_config_toml_that_does_not_read_is_left_as_it_stands() {
    let world = World::new();
    world.plant(CONFIG, "default_model = \n");
    let out = world
        .sandbox
        .program(&["install", "kimi-code", "install", "--mcp-url", URL]);
    let said = format!("{}{}", stdout(&out), String::from_utf8_lossy(&out.stderr));
    assert!(said.contains("was not changed"), "{said}");
    assert_eq!(world.read(CONFIG), "default_model = \n");
}

/// An entry under Council's mark whose command runs the program of another hooks root (the person
/// moved it) is still Council's: the install puts its own in its place rather than refusing.
#[test]
fn an_entry_under_council_s_mark_from_another_hooks_root_is_replaced() {
    let world = World::new();
    let moved = "# Written by AI Council's hook installer; its --uninstall takes this entry out.\n[[hooks]]\nevent = \"Stop\"\ncommand = \"/elsewhere/ai-council-bin/council-hooks --agent kimi-code finish-analysis\"\ntimeout = 10\n";
    world.plant(CONFIG, &format!("{SETTINGS}{moved}"));
    world.ok("install");
    assert!(
        !world.read(CONFIG).contains("/elsewhere/"),
        "{}",
        world.read(CONFIG)
    );
    assert_eq!(world.council_s().len(), HOOKS.len());
}

/// The KB-first gate, a file's knowledge, recall and the hand-over read Kimi's own session record
/// (HK-7.40). Kimi runs the hooks of a call at once and hands its model only the refusal of the hook
/// registered FIRST (measured on 2.8.1), so the hand-over — a debt its witness settles — is first.
#[test]
fn kimi_hands_over_first_of_the_hooks_that_refuse_a_call() {
    let world = World::new();
    world.ok("install");
    let council = world.council_s();
    let before_a_call: Vec<&str> = council
        .iter()
        .filter(|e| e["event"] == "PreToolUse")
        .filter_map(|e| e["command"].as_str()?.rsplit(' ').next())
        .collect();
    assert_eq!(
        before_a_call,
        ["deliver-to-agent", "context", "kb-gate", "recall-trigger"]
    );
    let knowledge = "^mcp__ai-council__(list_knowledge|get_knowledge|brief_me_on|list_conventions|ask_question)$";
    for (hook, matcher) in [
        ("deliver-to-agent", "^(Bash|Read|Write|Edit)$"),
        ("kb-gate", "^(Bash|Read|Write|Edit)$"),
        ("recall-trigger", "^(Bash|Write|Edit)$"),
        ("kb-marker", knowledge),
        (
            "knowledge-read",
            "^mcp__ai-council__(get_knowledge|brief_me_on)$",
        ),
    ] {
        assert_eq!(hook_named(&council, hook)["matcher"], matcher, "{hook}");
    }
}

/// Council's entry for `hook` among `council`'s entries, found by its command, not its place.
fn hook_named<'a>(council: &'a [Value], hook: &str) -> &'a Value {
    let suffix = format!(" {hook}");
    council
        .iter()
        .find(|e| e["command"].as_str().is_some_and(|c| c.ends_with(&suffix)))
        .expect("Council's hook is registered")
}
