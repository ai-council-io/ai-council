//! The agent registry (`agents.json`) as the program carries it: every record complete, every
//! defect in a record named, and what the program finds of the agents on a machine.

mod support;

use std::fs;

use council_hooks::agents::{problems, TABLE};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

fn table() -> Value {
    serde_json::from_str(TABLE).expect("the table is JSON")
}

fn agent_mut<'a>(table: &'a mut Value, id: &str) -> &'a mut Value {
    let agents = table["agents"].as_array_mut().unwrap();
    agents.iter_mut().find(|agent| agent["id"] == id).unwrap()
}

/// The problems of the real table after `edit`; the real table itself must have none, so a
/// problem that appears is the edit's and nothing else's.
fn problems_after(edit: impl FnOnce(&mut Value)) -> Vec<String> {
    assert_eq!(
        problems(TABLE),
        Vec::<String>::new(),
        "control: the real table"
    );
    let mut broken = table();
    edit(&mut broken);
    problems(&broken.to_string())
}

fn names(found: &[String], id: &str, words: &[&str]) -> bool {
    found.iter().any(|problem| {
        problem.starts_with(&format!("{id}: ")) && words.iter().all(|w| problem.contains(w))
    })
}

#[test]
fn the_table_the_program_carries_has_no_problems_and_holds_the_agents() {
    assert_eq!(problems(TABLE), Vec::<String>::new());
    let ids: Vec<String> = table()["agents"]
        .as_array()
        .unwrap()
        .iter()
        .map(|agent| agent["id"].as_str().unwrap().to_owned())
        .collect();
    for known in [
        "claude-code",
        "claude-desktop",
        "codex",
        "qwen-code",
        "cursor",
        "opencode",
    ] {
        assert!(
            ids.contains(&known.to_owned()),
            "{known} is missing from {ids:?}"
        );
    }
    assert!(
        ids.len() >= 30,
        "the registry shrank to {} agents",
        ids.len()
    );
}

#[test]
fn a_level_left_out_is_named() {
    let found = problems_after(|t| {
        agent_mut(t, "claude-code")["levels"]
            .as_object_mut()
            .unwrap()
            .remove("skill");
    });
    assert!(names(&found, "claude-code", &["skill"]), "{found:?}");
}

#[test]
fn an_agent_with_no_install_record_is_named() {
    let found = problems_after(|t| {
        agent_mut(t, "codex")
            .as_object_mut()
            .unwrap()
            .remove("install");
    });
    assert!(names(&found, "codex", &["install"]), "{found:?}");
}

#[test]
fn a_pending_install_must_name_a_tracker_item() {
    let found = problems_after(|t| agent_mut(t, "codex")["install"] = json!({"pending": "later"}));
    assert!(names(&found, "codex", &["pending", "HK-"]), "{found:?}");
}

#[test]
fn an_unknown_level_must_say_where_to_find_out() {
    let found = problems_after(|t| {
        agent_mut(t, "qwen-code")["levels"]["rules"] = json!({"status": "unknown"})
    });
    assert!(
        names(&found, "qwen-code", &["rules", "look_in"]),
        "{found:?}"
    );
}

#[test]
fn an_absent_level_must_say_why() {
    let found =
        problems_after(|t| agent_mut(t, "cursor")["levels"]["rules"] = json!({"status": "absent"}));
    assert!(names(&found, "cursor", &["rules", "why"]), "{found:?}");
}

#[test]
fn a_supported_level_must_name_its_place() {
    let found =
        problems_after(|t| agent_mut(t, "codex")["levels"]["mcp"] = json!({"status": "supported"}));
    assert!(names(&found, "codex", &["mcp", "place"]), "{found:?}");
}

#[test]
fn supported_hooks_must_name_their_dialect() {
    let found = problems_after(|t| {
        agent_mut(t, "codex")["levels"]["hooks"]
            .as_object_mut()
            .unwrap()
            .remove("dialect");
    });
    assert!(names(&found, "codex", &["hooks", "dialect"]), "{found:?}");
}

#[test]
fn a_target_cannot_install_a_level_the_agent_lacks() {
    let found = problems_after(|t| {
        agent_mut(t, "claude-code")["levels"]["hooks"] = json!({"status": "absent", "why": "test"});
    });
    assert!(
        names(
            &found,
            "claude-code",
            &["install", "hooks", "not supported"]
        ),
        "{found:?}"
    );
}

#[test]
fn a_supported_level_a_target_skips_must_say_why() {
    let found = problems_after(|t| agent_mut(t, "claude-code")["install"]["withheld"] = json!({}));
    assert!(
        names(&found, "claude-code", &["install", "rules", "withheld"]),
        "{found:?}"
    );
}

#[test]
fn a_target_is_named_after_its_agent() {
    let found =
        problems_after(|t| agent_mut(t, "claude-code")["install"]["target"] = json!("claude"));
    assert!(
        names(&found, "claude-code", &["install", "target", "claude-code"]),
        "{found:?}"
    );
}

#[test]
fn an_agent_listed_twice_is_named() {
    let found = problems_after(|t| {
        let first = t["agents"][0].clone();
        t["agents"].as_array_mut().unwrap().push(first);
    });
    assert!(names(&found, "claude-code", &["twice"]), "{found:?}");
}

#[test]
fn a_table_that_is_not_json_is_one_problem() {
    let found = problems("{ not json");
    assert_eq!(found.len(), 1, "{found:?}");
    assert!(found[0].contains("not JSON"), "{found:?}");
}

#[test]
fn agents_prints_the_table_it_carries() {
    let sandbox = Sandbox::new();
    let output = sandbox.program(&["agents"]);
    assert_eq!(output.status.code(), Some(0));
    assert_eq!(stdout(&output), TABLE);
}

/// A sandbox whose PATH holds only `binaries`, each an executable stand-in, and whose HOME holds
/// only `dirs`.
fn machine(binaries: &[&str], dirs: &[&str]) -> Sandbox {
    let mut sandbox = Sandbox::new();
    let bin = sandbox.path().join("bin");
    fs::create_dir_all(&bin).unwrap();
    for name in binaries {
        support::write_executable(&bin.join(name), "#!/bin/sh\n");
    }
    for dir in dirs {
        fs::create_dir_all(sandbox.path().join("home").join(dir)).unwrap();
    }
    sandbox.set("PATH", &bin.display().to_string());
    sandbox
}

fn found_ids(sandbox: &Sandbox) -> Vec<String> {
    let output = sandbox.program(&["agents", "--found"]);
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    stdout(&output)
        .lines()
        .map(|line| line.split('\t').next().unwrap().to_owned())
        .collect()
}

#[test]
fn found_names_the_agents_on_this_machine_and_nothing_else() {
    assert_eq!(
        found_ids(&machine(&[], &[])),
        Vec::<String>::new(),
        "control: an empty machine"
    );
    let sandbox = machine(&["codex"], &[".cursor"]);
    assert_eq!(found_ids(&sandbox), ["codex", "cursor"]);
}

/// The agents found on a machine whose PATH holds only `binaries` and whose HOME holds only `files`.
fn found_with(binaries: &[&str], files: &[&str]) -> Vec<String> {
    let sandbox = machine(binaries, &[]);
    for file in files {
        let path = sandbox.path().join("home").join(file);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, "{}").unwrap();
    }
    found_ids(&sandbox)
}

const VS_CODE_LOCK: &str = ".copilot/ide/2b5f1c.lock";

/// `~/.copilot` is not proof of Copilot CLI: the Copilot extension of VS Code drops lock files into
/// `~/.copilot/ide/` (codegraph `src/installer/targets/copilot-cli.ts`, `cliConfigDirPresent`), and
/// Council's own entries there are what an earlier install left. Only the CLI's own state counts —
/// `knowledge/note/4c903f572ae34cf68d4f0051959870b2`.
#[test]
fn copilot_cli_is_not_found_by_what_others_leave_in_its_directory() {
    let none = Vec::<String>::new();
    assert_eq!(found_with(&[], &[VS_CODE_LOCK]), none, "VS Code's lock");
    let council_s_own = [
        VS_CODE_LOCK,
        ".copilot/mcp-config.json",
        ".copilot/copilot-instructions.md",
        ".copilot/skills/ai-council/SKILL.md",
    ];
    assert_eq!(found_with(&[], &council_s_own), none, "what Council wrote");
}

#[test]
fn copilot_cli_is_found_by_its_own_state_or_its_program() {
    for own in [
        ".copilot/config.json",
        ".copilot/settings.json",
        ".copilot/session-state/s.json",
        ".copilot/session-store.db",
        ".copilot/command-history-state/h.json",
    ] {
        assert_eq!(
            found_with(&[], &[VS_CODE_LOCK, own]),
            ["copilot-cli"],
            "{own}"
        );
    }
    assert_eq!(found_with(&["copilot"], &[]), ["copilot-cli"], "on PATH");
}

/// Everything Council writes for Kilo Code: its MCP server in `kilo.jsonc`, the skill, the plugin with
/// its registration, and the rules — what a person who removed Kilo has left of Council.
const KILO_COUNCIL_S_OWN: [&str; 5] = [
    ".config/kilo/kilo.jsonc",
    ".config/kilo/skills/ai-council/SKILL.md",
    ".config/kilo/plugin/ai-council.js",
    ".config/kilo/plugin/ai-council.json",
    ".kilo/rules/ai-council.md",
];

/// Council writes into `~/.config/kilo`, and `kilo.jsonc` there is written by Kilo and by Council
/// alike, so neither the directory nor that file is proof of Kilo; Kilo's own state is. Measured on
/// 7.8.40: the CLI and the VS Code extension, which runs the same `kilo serve`, both create
/// `~/.local/share/kilo` and `~/.config/kilo/.bash-permission-migrated` on their first start —
/// `knowledge/note/74655690c656491288392b4d2a7d309f`.
#[test]
fn kilo_code_is_not_found_by_what_council_leaves_for_it() {
    assert_eq!(
        found_with(&[], &KILO_COUNCIL_S_OWN),
        Vec::<String>::new(),
        "what Council wrote"
    );
}

#[test]
fn kilo_code_is_found_by_its_own_state_or_its_program() {
    for own in [
        ".local/share/kilo/kilo.db",
        ".config/kilo/.bash-permission-migrated",
        ".config/kilo/package.json",
        ".kilocode/rules/old.md",
    ] {
        let mut files = KILO_COUNCIL_S_OWN.to_vec();
        files.push(own);
        assert_eq!(found_with(&[], &files), ["kilo-code"], "{own}");
    }
    for program in ["kilo", "kilocode"] {
        assert_eq!(found_with(&[program], &[]), ["kilo-code"], "{program}");
    }
}

#[test]
fn kilo_code_s_data_follows_xdg_data_home() {
    let mut sandbox = machine(&[], &[]);
    let data = sandbox.path().join("home/data");
    fs::create_dir_all(data.join("kilo")).unwrap();
    assert_eq!(
        found_ids(&sandbox),
        Vec::<String>::new(),
        "control: not at ~/.local/share"
    );
    sandbox.set("XDG_DATA_HOME", &data.display().to_string());
    assert_eq!(found_ids(&sandbox), ["kilo-code"]);
}

/// Kimi Code (`@moonshot-ai/kimi-code`) shares its program name `kimi` with the archived kimi-cli, so
/// the program on PATH proves neither; only what Kimi Code itself keeps in its home does — measured on
/// 2.8.1 in a sandbox: its first run writes `device_id` and `projects.json` even with no model set,
/// and `sessions/` and `session_index.jsonl` with one. Council's own entries there are no proof.
#[test]
fn kimi_code_is_found_by_its_own_state_and_not_by_the_program_it_shares_with_kimi_cli() {
    let none = Vec::<String>::new();
    assert_eq!(
        found_with(&["kimi"], &[]),
        none,
        "the archived kimi-cli's program"
    );
    assert_eq!(
        found_with(&[], &[".kimi/config.toml"]),
        none,
        "the archived kimi-cli's home"
    );
    let council_s_own = [
        ".kimi-code/mcp.json",
        ".kimi-code/AGENTS.md",
        ".kimi-code/skills/ai-council/SKILL.md",
    ];
    assert_eq!(found_with(&[], &council_s_own), none, "what Council wrote");
    for own in [
        ".kimi-code/device_id",
        ".kimi-code/projects.json",
        ".kimi-code/session_index.jsonl",
        ".kimi-code/sessions/wd_x/s/state.json",
    ] {
        assert_eq!(found_with(&[], &[own]), ["kimi-code"], "{own}");
    }
}

#[test]
fn kimi_code_s_places_follow_kimi_code_home() {
    let mut sandbox = machine(&[], &[]);
    let home = sandbox.path().join("home").display().to_string();
    let places = here(&sandbox, "kimi-code")["places"].clone();
    assert_eq!(places["mcp"], format!("{home}/.kimi-code/mcp.json"));
    assert_eq!(places["skill"], format!("{home}/.kimi-code/skills"));
    assert_eq!(places["rules"], format!("{home}/.kimi-code/AGENTS.md"));
    let elsewhere = sandbox.path().join("kimi-home");
    fs::create_dir_all(&elsewhere).unwrap();
    fs::write(elsewhere.join("device_id"), "x").unwrap();
    assert_eq!(
        found_ids(&sandbox),
        Vec::<String>::new(),
        "control: not at ~/.kimi-code"
    );
    sandbox.set("KIMI_CODE_HOME", &elsewhere.display().to_string());
    assert_eq!(found_ids(&sandbox), ["kimi-code"]);
    let elsewhere = elsewhere.display().to_string();
    let places = here(&sandbox, "kimi-code")["places"].clone();
    assert_eq!(places["mcp"], format!("{elsewhere}/mcp.json"));
    assert_eq!(places["rules"], format!("{elsewhere}/AGENTS.md"));
}

#[test]
fn copilot_cli_s_directory_follows_copilot_home() {
    let mut sandbox = machine(&[], &[]);
    let home = sandbox.path().join("home/copilot-home");
    fs::create_dir_all(&home).unwrap();
    fs::write(home.join("config.json"), "{}").unwrap();
    assert_eq!(
        found_ids(&sandbox),
        Vec::<String>::new(),
        "control: not at ~/.copilot"
    );
    sandbox.set("COPILOT_HOME", &home.display().to_string());
    assert_eq!(found_ids(&sandbox), ["copilot-cli"]);
}

#[test]
fn a_directory_that_counts_only_holding_something_names_what() {
    let edit = |holding: Value| {
        problems_after(|t| {
            agent_mut(t, "copilot-cli")["detect"]["dirs"] =
                json!([{"place": "~/.copilot", "holding": holding}]);
        })
    };
    for bad in [
        json!([]),
        json!(["ide/x"]),
        json!(["..", "config.json"]),
        json!("config.json"),
        json!([""]),
    ] {
        let found = edit(bad.clone());
        assert!(
            names(&found, "copilot-cli", &["detect", "holding"]),
            "{bad}: {found:?}"
        );
    }
    assert_eq!(
        edit(json!(["config.json"])),
        Vec::<String>::new(),
        "control"
    );
    let found = problems_after(|t| {
        agent_mut(t, "copilot-cli")["detect"]["dirs"] =
            json!([{"place": "", "holding": ["config.json"]}]);
    });
    assert!(names(&found, "copilot-cli", &["detect"]), "{found:?}");
}

fn found_line(fields: [&str; 6]) -> String {
    fields.join("\t")
}

/// The sixth column of `agents --found` for `id`, as the program's adapter declares its lacks.
fn lacks_field(id: &str) -> String {
    let said: Vec<String> = council_hooks::adapters::lacks(id)
        .iter()
        .map(|(hook, _, why)| format!("{hook}={why}"))
        .collect();
    assert!(
        said.iter()
            .any(|entry| entry.starts_with("cleanup-dedup:session-end=")),
        "control: {id} hands a hook no session end, and the sweep is what learns it"
    );
    said.join("|")
}

#[test]
fn found_says_what_it_saw_and_what_council_puts_there() {
    let sandbox = machine(&["claude"], &[".codex"]);
    let lines: Vec<String> = stdout(&sandbox.program(&["agents", "--found"]))
        .lines()
        .map(str::to_owned)
        .collect();
    let bin = format!("binary {}", sandbox.path().join("bin/claude").display());
    let codex_home = format!("directory {}", sandbox.path().join("home/.codex").display());
    let codex_lacks = lacks_field("codex");
    let expected = [
        found_line([
            "claude-code",
            "Claude Code",
            &bin,
            "hooks,mcp,skill",
            "rules=withheld",
            "-",
        ]),
        found_line([
            "codex",
            "Codex CLI",
            &codex_home,
            "hooks,mcp,skill,rules",
            "-",
            &codex_lacks,
        ]),
    ];
    assert_eq!(lines, expected);
}

/// The hooks an agent's adapter cannot serve, named with why (HK invariant 11): the installer puts them
/// beside the levels it did not install, in the line to the person and the report Council shows.
#[test]
fn found_names_the_hooks_an_agent_cannot_run_and_why() {
    let sandbox = machine(&["omp", "agy"], &[]);
    let out = stdout(&sandbox.program(&["agents", "--found"]));
    let lacks = |id: &str| -> String {
        let line = out
            .lines()
            .find(|line| line.starts_with(&format!("{id}\t")))
            .expect(id);
        line.split('\t').nth(5).unwrap_or("").to_owned()
    };
    for id in ["oh-my-pi", "antigravity"] {
        let said = lacks(id);
        let tree = said
            .split('|')
            .find(|entry| entry.starts_with("knowledge-tree="))
            .unwrap_or_else(|| panic!("{id}: {said:?}"));
        assert!(
            tree.len() > "knowledge-tree=".len() + 20,
            "{id}: the why is said: {said:?}"
        );
        assert!(!said.contains('\t'), "{id}: one column");
    }
}

fn here(sandbox: &Sandbox, id: &str) -> Value {
    let output = sandbox.program(&["agents", "--here"]);
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    let all: Value = serde_json::from_str(&stdout(&output)).unwrap();
    all.as_array()
        .unwrap()
        .iter()
        .find(|agent| agent["id"] == id)
        .unwrap()
        .clone()
}

#[test]
fn here_resolves_places_through_the_agents_own_variables() {
    let mut sandbox = machine(&[], &[]);
    let home = sandbox.path().join("home").display().to_string();
    assert_eq!(
        here(&sandbox, "codex")["places"]["hooks"],
        format!("{home}/.codex/hooks.json")
    );
    let elsewhere = sandbox.path().join("codex-home").display().to_string();
    sandbox.set("CODEX_HOME", &elsewhere);
    assert_eq!(
        here(&sandbox, "codex")["places"]["hooks"],
        format!("{elsewhere}/hooks.json")
    );
    assert_eq!(
        here(&sandbox, "codex")["found"],
        Value::Null,
        "nothing of Codex is on this machine"
    );
}

#[test]
fn here_names_places_only_for_levels_the_agent_supports() {
    let sandbox = machine(&[], &[]);
    let places = here(&sandbox, "claude-desktop")["places"].clone();
    assert_eq!(
        place_names(&places),
        ["hooks", "mcp"],
        "Claude Desktop takes its plugin's hooks and MCP: {places}"
    );

    // A level that is not supported names no place even when its record carries one.
    let mut edited = table();
    agent_mut(&mut edited, "claude-desktop")["levels"]["skill"] =
        json!({"status": "unknown", "look_in": "test", "place": "~/somewhere"});
    let env = sandbox.env();
    let rows = council_hooks::agents_here::here_json(&edited, &env, "linux");
    let desktop = rows
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["id"] == "claude-desktop")
        .unwrap();
    assert_eq!(place_names(&desktop["places"]), ["hooks", "mcp"]);
}

/// The names of the levels an agent's places are given for.
fn place_names(places: &Value) -> Vec<&str> {
    places
        .as_object()
        .unwrap()
        .keys()
        .map(String::as_str)
        .collect()
}

/// Copilot in VS Code's hooks are Copilot CLI's directory (HK-7.35): the level says whose target
/// writes it, and the registry holds that target to the same place.
#[test]
fn a_level_another_agent_installs_names_an_agent_that_installs_it_there() {
    let found = problems_after(|t| {
        agent_mut(t, "copilot-vscode")["levels"]["hooks"]["installed_by"] = "codex".into();
    });
    assert!(
        names(&found, "copilot-vscode", &["installed_by", "codex"]),
        "{found:?}"
    );
    let found = problems_after(|t| {
        agent_mut(t, "copilot-cli")["levels"]["hooks"]["place"] = "~/.copilot/other".into();
    });
    assert!(
        names(&found, "copilot-vscode", &["installed_by", "same place"]),
        "{found:?}"
    );
}

#[test]
fn a_level_another_agent_installs_is_withheld_from_the_agent_s_own_target() {
    let found = problems_after(|t| {
        agent_mut(t, "copilot-vscode")["install"]["withheld"]
            .as_object_mut()
            .unwrap()
            .remove("hooks");
    });
    assert!(
        names(&found, "copilot-vscode", &["installed_by", "withheld"]),
        "{found:?}"
    );
}

#[test]
fn hooks_of_an_unknown_dialect_must_say_where_to_find_out() {
    let found = problems_after(|t| {
        agent_mut(t, "copilot-vscode")["levels"]["hooks"]
            .as_object_mut()
            .unwrap()
            .remove("look_in");
    });
    assert!(
        names(&found, "copilot-vscode", &["hooks", "look_in"]),
        "{found:?}"
    );
}

#[test]
fn an_unknown_flag_exits_1() {
    let output = Sandbox::new().program(&["agents", "--everything"]);
    assert_eq!(output.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&output.stderr).contains("usage: council-hooks agents"));
}

/// The table `build.rs` writes for the hook path says what `agents.json` says, agent by agent.
#[test]
fn the_hook_path_table_is_the_registry_s_hooks_level() {
    let built: Vec<[String; 6]> = council_hooks::agents::AGENT_HOOKS
        .iter()
        .map(|row| {
            [
                row.id,
                row.name,
                row.status,
                row.dialect,
                row.why,
                row.look_in,
            ]
            .map(str::to_owned)
        })
        .collect();
    assert_eq!(built, hooks_levels_of_the_table());
}

fn hooks_levels_of_the_table() -> Vec<[String; 6]> {
    let table: Value = serde_json::from_str(TABLE).unwrap();
    let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
    let row = |agent: &Value| {
        let hooks = &agent["levels"]["hooks"];
        [
            &agent["id"],
            &agent["name"],
            &hooks["status"],
            &hooks["dialect"],
            &hooks["why"],
            &hooks["look_in"],
        ]
        .map(text)
    };
    table["agents"]
        .as_array()
        .unwrap()
        .iter()
        .map(row)
        .collect()
}

/// Cursor's hooks are installed, and the line says first, of the whole level, that they are not
/// checked live (HK-D14) — the installer tells the person and Council from this column.
#[test]
fn found_says_cursor_s_hooks_are_not_checked_live() {
    let sandbox = machine(&[], &[".cursor"]);
    let out = stdout(&sandbox.program(&["agents", "--found"]));
    let fields: Vec<&str> = out.trim_end().split('\t').collect();
    assert_eq!(fields[0], "cursor", "{out}");
    assert_eq!(fields[3], "hooks,mcp", "{out}");
    let (first, rest) = fields[5]
        .split_once('|')
        .expect("lacks follow the level's word");
    assert!(
        first.starts_with("hooks=") && first.contains("documentation"),
        "{first}"
    );
    assert!(rest.contains("deliver-to-agent="), "{rest}");
}

#[test]
fn an_mcp_entry_the_program_writes_names_its_form() {
    let found = problems_after(|t| agent_mut(t, "zed")["install"]["mcp"] = json!({"form": "sse"}));
    assert!(
        names(&found, "zed", &["install", "mcp", "form"]),
        "{found:?}"
    );
}

#[test]
fn an_mcp_entry_the_program_writes_needs_the_key_its_servers_live_under() {
    let found = problems_after(|t| {
        let mcp = &mut agent_mut(t, "zed")["levels"]["mcp"];
        mcp.as_object_mut().unwrap().remove("key");
    });
    assert!(
        names(&found, "zed", &["install", "mcp", "key"]),
        "{found:?}"
    );
}

#[test]
fn an_mcp_entry_s_extra_fields_placeholder_and_note_have_their_shapes() {
    for (field, wrong) in [
        ("extra", json!(["type"])),
        ("placeholder", json!(1)),
        ("url_key", json!("")),
        ("note", json!(true)),
        ("act", json!(["restart"])),
    ] {
        let found = problems_after(|t| agent_mut(t, "kilo-code")["install"]["mcp"][field] = wrong);
        assert!(
            names(&found, "kilo-code", &["install", "mcp", field]),
            "{field}: {found:?}"
        );
    }
}

#[test]
fn an_mcp_entry_for_an_agent_council_puts_no_server_into_is_named() {
    let found = problems_after(|t| {
        agent_mut(t, "kilo-code")["install"]["levels"] = json!(["skill"]);
        agent_mut(t, "kilo-code")["install"]["withheld"] = json!({"mcp": "test"});
    });
    assert!(
        names(&found, "kilo-code", &["install", "mcp", "not installed"]),
        "{found:?}"
    );
}

#[test]
fn an_mcp_entry_in_yaml_settings_is_under_one_key_and_only_a_bridge_has_a_stdio_form() {
    let path = problems_after(|t| {
        agent_mut(t, "hermes")["levels"]["mcp"]["key"] = json!(["a", "b"]);
    });
    assert!(
        names(&path, "hermes", &["install", "mcp", "YAML"]),
        "{path:?}"
    );
    let remote = problems_after(|t| {
        agent_mut(t, "hermes")["install"]["mcp"]["stdio"] = json!({"env_key": "envs"});
    });
    let wrong = problems_after(|t| {
        agent_mut(t, "goose")["install"]["mcp"]["stdio"]["argv"] = json!("yes");
    });
    for (agent, found) in [("hermes", remote), ("goose", wrong)] {
        assert!(
            names(&found, agent, &["install", "mcp", "stdio"]),
            "{agent}: {found:?}"
        );
    }
    assert!(problems_after(|_| {}).is_empty(), "the registry as it is");
}

/// An `install.hooks` entry with one thing wrong, named.
fn wrong_hooks_entries() -> Vec<(&'static str, Value)> {
    vec![
        (
            "key",
            json!({"rows": [{"event": "e", "hook": "h", "timeout": 5}]}),
        ),
        ("rows", json!({"key": "hooks", "rows": []})),
        (
            "timeout",
            json!({"key": "hooks", "rows": [{"event": "e", "hook": "h"}]}),
        ),
        (
            "note",
            json!({"key": "hooks", "rows": [{"event": "e", "hook": "h", "timeout": 5}], "note": 1}),
        ),
        (
            "act",
            json!({"key": "hooks", "rows": [{"event": "e", "hook": "h", "timeout": 5}], "act": 1}),
        ),
    ]
}

#[test]
fn hooks_the_program_writes_have_their_key_rows_and_format() {
    for (what, wrong) in wrong_hooks_entries() {
        let found = problems_after(|t| agent_mut(t, "hermes")["install"]["hooks"] = wrong);
        assert!(
            names(&found, "hermes", &["install", "hooks"]),
            "{what}: {found:?}"
        );
    }
    let json_hooks =
        problems_after(|t| agent_mut(t, "hermes")["levels"]["hooks"]["format"] = json!("json"));
    assert!(
        names(&json_hooks, "hermes", &["install", "hooks", "YAML"]),
        "{json_hooks:?}"
    );
}

#[test]
fn hooks_in_a_json_file_name_their_file_only_where_it_is_council_s_own() {
    let codex_file = problems_after(|t| {
        agent_mut(t, "codex")["install"]["hooks"]["file"] = json!("ai-council.json");
    });
    let grok_no_file = problems_after(|t| {
        let hooks = agent_mut(t, "grok-build")["install"]["hooks"]
            .as_object_mut()
            .unwrap();
        hooks.remove("file");
    });
    let matcher = problems_after(|t| {
        agent_mut(t, "codex")["install"]["hooks"]["rows"][0]["matcher"] = json!(7);
    });
    for (agent, found) in [
        ("codex", codex_file),
        ("grok-build", grok_no_file),
        ("codex", matcher),
    ] {
        assert!(
            names(&found, agent, &["install", "hooks"]),
            "{agent}: {found:?}"
        );
    }
}

/// TOML settings take either form since HK-7.43 (Codex goes through the bridge); a field of the entry
/// is still text.
#[test]
fn an_mcp_entry_in_toml_settings_has_text_fields() {
    let headers =
        problems_after(|t| agent_mut(t, "codex")["install"]["mcp"]["headers_key"] = json!(1));
    assert!(
        names(&headers, "codex", &["mcp", "headers_key"]),
        "{headers:?}"
    );
}

#[test]
fn an_mcp_entry_in_a_dsh_loader_patch_is_a_bridge_row_council_inserts() {
    let http = problems_after(|t| {
        agent_mut(t, "deepseek-harness")["install"]["mcp"]["form"] = json!("http")
    });
    let key = problems_after(|t| {
        agent_mut(t, "deepseek-harness")["levels"]["mcp"]["key"] = json!("mcp-manager")
    });
    for found in [http, key] {
        assert!(
            names(
                &found,
                "deepseek-harness",
                &["install", "mcp", "dsh loader patch"]
            ),
            "{found:?}"
        );
    }
}

/// The retired agents' table (`retired-agents.json`): Aider's record is the one that lists a rules
/// file of Council's own in the agent's settings.
const RETIRED: &str = include_str!("../retired-agents.json");

fn retired_problems_after(edit: impl FnOnce(&mut Value)) -> Vec<String> {
    assert_eq!(
        problems(RETIRED),
        Vec::<String>::new(),
        "control: the real table"
    );
    let mut broken: Value = serde_json::from_str(RETIRED).unwrap();
    edit(&mut broken);
    problems(&broken.to_string())
}

#[test]
fn rules_in_a_file_of_council_s_own_need_the_list_that_names_it() {
    let no_key = retired_problems_after(|t| {
        let rules = &mut agent_mut(t, "aider")["levels"]["rules"];
        rules.as_object_mut().unwrap().remove("key");
    });
    let no_file = retired_problems_after(|t| agent_mut(t, "aider")["install"]["rules"] = json!({}));
    for found in [no_key, no_file] {
        assert!(names(&found, "aider", &["install", "rules"]), "{found:?}");
    }
}

#[test]
fn only_a_retired_agent_s_record_lists_a_rules_file_of_council_s_own() {
    let mut aider: Value = serde_json::from_str::<Value>(RETIRED).unwrap()["agents"]
        .as_array()
        .unwrap()
        .iter()
        .find(|agent| agent["id"] == "aider")
        .cloned()
        .unwrap();
    aider.as_object_mut().unwrap().remove("retired");

    let found = problems_after(|t| t["agents"].as_array_mut().unwrap().push(aider));

    assert_eq!(
        found,
        ["aider: install: rules file — Council's own file listed in the agent's settings — is only \
          taken out, so only a retired agent's record carries it"]
    );
}

#[test]
fn a_json_hooks_layout_carries_what_it_needs_and_nothing_it_cannot_use() {
    let cursor_matcher = problems_after(|t| {
        agent_mut(t, "cursor")["install"]["hooks"]["rows"][0]["matcher"] = json!("x");
    });
    let cursor_no_version = problems_after(|t| {
        let hooks = agent_mut(t, "cursor")["install"]["hooks"]
            .as_object_mut()
            .unwrap();
        hooks.remove("version");
    });
    let entry_unnamed = problems_after(|t| {
        let hooks = agent_mut(t, "antigravity")["install"]["hooks"]
            .as_object_mut()
            .unwrap();
        hooks.remove("entry");
    });
    for (agent, found) in [
        ("cursor", cursor_matcher),
        ("cursor", cursor_no_version),
        ("antigravity", entry_unnamed),
    ] {
        assert!(
            names(&found, agent, &["install", "hooks"]),
            "{agent}: {found:?}"
        );
    }
}

#[test]
fn a_json_hooks_layout_is_one_the_engine_knows_and_a_guard_is_text() {
    let unknown = problems_after(|t| {
        agent_mut(t, "qwen-code")["install"]["hooks"]["layout"] = json!("lines");
    });
    let guard = problems_after(|t| {
        agent_mut(t, "gemini-cli")["install"]["hooks"]["guard"] = json!(1);
    });
    for (agent, found) in [("qwen-code", unknown), ("gemini-cli", guard)] {
        assert!(
            names(&found, agent, &["install", "hooks"]),
            "{agent}: {found:?}"
        );
    }
}

/// Factory Droid drops a hooks file that names one event it does not know (1.25.0, HK-7.35), so a
/// row of the `top` layout runs only on an event of the agent's own list.
#[test]
fn a_hooks_file_with_events_at_its_top_carries_only_events_the_agent_knows() {
    assert!(problems_after(|_| {}).is_empty());
    let unknown_event = problems_after(|t| {
        agent_mut(t, "factory-droid")["install"]["hooks"]["rows"][0]["event"] =
            json!("PermissionRequest");
    });
    let no_events = problems_after(|t| {
        let hooks = &mut agent_mut(t, "factory-droid")["levels"]["hooks"];
        hooks.as_object_mut().unwrap().remove("events");
    });
    let with_a_file = problems_after(|t| {
        agent_mut(t, "factory-droid")["install"]["hooks"]["file"] = json!("ai-council.json");
    });
    for found in [unknown_event, no_events, with_a_file] {
        assert!(
            names(&found, "factory-droid", &["install", "hooks"]),
            "{found:?}"
        );
    }
}

/// Kimi Code refuses a whole `config.toml` whose hook names an event it does not know (2.8.1,
/// HK-7.35), so a TOML hooks row runs only on an event of the agent's own list, under a named array.
#[test]
fn hooks_in_toml_carry_only_events_the_agent_knows_under_a_named_array() {
    let unknown_event = problems_after(|t| {
        agent_mut(t, "kimi-code")["install"]["hooks"]["rows"][0]["event"] = json!("BeforeTool");
    });
    let no_key = problems_after(|t| {
        let hooks = &mut agent_mut(t, "kimi-code")["install"]["hooks"];
        hooks.as_object_mut().unwrap().remove("key");
    });
    for found in [unknown_event, no_key] {
        assert!(
            names(&found, "kimi-code", &["install", "hooks"]),
            "{found:?}"
        );
    }
}

#[test]
fn windows_shells_are_known_shells_with_their_source() {
    let unknown_shell = problems_after(|t| {
        agent_mut(t, "codex")["install"]["hooks"]["windows_shells"] = json!(["bash"]);
    });
    let no_source = problems_after(|t| {
        let hooks = &mut agent_mut(t, "cursor")["install"]["hooks"];
        hooks
            .as_object_mut()
            .unwrap()
            .remove("windows_shells_source");
    });
    let empty = problems_after(|t| {
        agent_mut(t, "gemini-cli")["install"]["hooks"]["windows_shells"] = json!([]);
    });
    for (agent, found) in [
        ("codex", unknown_shell),
        ("cursor", no_source),
        ("gemini-cli", empty),
    ] {
        assert!(
            names(&found, agent, &["install: hooks windows_shells"]),
            "{agent}: {found:?}"
        );
    }
}

#[test]
fn a_shared_rules_block_names_its_agents_in_text() {
    let found = problems_after(|t| {
        agent_mut(t, "gemini-cli")["install"]["rules"]["name"] = json!(["Gemini CLI"]);
    });
    assert!(
        names(&found, "gemini-cli", &["install: rules name is"]),
        "{found:?}"
    );
}

#[test]
fn a_plugin_the_program_puts_in_names_its_file_its_events_and_its_time_limit() {
    let no_events = problems_after(|t| {
        let hooks = agent_mut(t, "pi")["install"]["hooks"]
            .as_object_mut()
            .unwrap();
        hooks.remove("events");
    });
    let rows_too = problems_after(|t| {
        agent_mut(t, "pi")["install"]["hooks"]["rows"] =
            json!([{"event": "e", "hook": "update-notice", "timeout": 5}]);
    });
    let no_file =
        problems_after(|t| agent_mut(t, "opencode")["install"]["hooks"]["plugin"] = json!(""));
    let no_limit =
        problems_after(|t| agent_mut(t, "oh-my-pi")["install"]["hooks"]["timeout_s"] = json!(0));
    let not_hooks = problems_after(|t| {
        agent_mut(t, "oh-my-pi")["install"]["hooks"]["events"]["session_start"] =
            json!("self-update");
    });
    for (agent, found) in [
        ("pi", no_events),
        ("pi", rows_too),
        ("opencode", no_file),
        ("oh-my-pi", no_limit),
        ("oh-my-pi", not_hooks),
    ] {
        assert!(
            names(&found, agent, &["install", "plugin"]),
            "{agent}: {found:?}"
        );
    }
}

/// Kilo Code loads single files from its plugins directory (`install.hooks.single_file`); the field
/// says `true` or is not there.
#[test]
fn a_plugin_of_one_file_says_so_with_true() {
    let found = problems_after(|t| {
        agent_mut(t, "kilo-code")["install"]["hooks"]["single_file"] = json!(false)
    });
    assert!(
        names(&found, "kilo-code", &["install", "plugin"]),
        "{found:?}"
    );
}

/// OpenClaw's plugin is a package (`install.hooks.with`): a non-empty list of files under Council's
/// package, for a plugin in a directory of its own — never beside `single_file`.
#[test]
fn a_plugin_package_names_its_other_files_under_council_s_package() {
    let beside_single = problems_after(|t| {
        agent_mut(t, "kilo-code")["install"]["hooks"]["with"] = json!(["kilo_plugin/package.json"])
    });
    let empty =
        problems_after(|t| agent_mut(t, "openclaw")["install"]["hooks"]["with"] = json!([]));
    let outside = problems_after(|t| {
        agent_mut(t, "openclaw")["install"]["hooks"]["with"] = json!(["../secret.json"])
    });
    let not_a_list = problems_after(|t| {
        agent_mut(t, "openclaw")["install"]["hooks"]["with"] = json!("openclaw_plugin/package.json")
    });
    for (agent, found) in [
        ("kilo-code", beside_single),
        ("openclaw", empty),
        ("openclaw", outside),
        ("openclaw", not_a_list),
    ] {
        assert!(
            names(&found, agent, &["install", "plugin"]),
            "{agent}: {found:?}"
        );
    }
}

#[test]
fn rules_of_council_s_own_in_a_rules_directory_name_a_file_and_nothing_else() {
    let both =
        problems_after(|t| agent_mut(t, "kiro")["install"]["rules"]["file"] = json!("~/x.md"));
    let empty =
        problems_after(|t| agent_mut(t, "cline")["install"]["rules"]["own_file"] = json!(""));
    let a_path = problems_after(|t| {
        agent_mut(t, "grok-build")["install"]["rules"]["own_file"] = json!("a/b.md")
    });
    for (agent, found) in [("kiro", both), ("cline", empty), ("grok-build", a_path)] {
        assert!(
            names(&found, agent, &["install: rules", "own_file"]),
            "{agent}: {found:?}"
        );
    }
}

#[test]
fn an_mcp_entry_s_fallback_place_and_why_a_key_is_needed_have_their_shapes() {
    let fallback =
        problems_after(|t| agent_mut(t, "opencode")["install"]["mcp"]["fallback_place"] = json!(3));
    let a_list_with_a_number = problems_after(|t| {
        agent_mut(t, "codebuddy")["install"]["mcp"]["fallback_place"] =
            json!(["~/.codebuddy.json", 3])
    });
    let an_empty_list = problems_after(|t| {
        agent_mut(t, "codebuddy")["install"]["mcp"]["fallback_place"] = json!([])
    });
    let why = problems_after(|t| {
        agent_mut(t, "claude-desktop")["install"]["mcp"]["no_environment"] = json!("")
    });
    let http_why =
        problems_after(|t| agent_mut(t, "hermes")["install"]["mcp"]["no_environment"] = json!("x"));
    for (agent, found, field) in [
        ("opencode", fallback, "fallback_place"),
        ("codebuddy", a_list_with_a_number, "fallback_place"),
        ("codebuddy", an_empty_list, "fallback_place"),
        ("claude-desktop", why, "no_environment"),
        ("hermes", http_why, "no_environment"),
    ] {
        assert!(
            names(&found, agent, &["install: mcp", field]),
            "{agent}: {found:?}"
        );
    }
}

/// `install.mcp.inherits_environment` (Kimi Code, Antigravity): a bridge whose agent hands it its own
/// environment carries no key; a boolean, only for a bridge, and never beside a variable to expand.
#[test]
fn inheriting_the_agent_s_environment_is_a_bridge_s_boolean_without_a_placeholder() {
    let http_inherits = problems_after(|t| {
        agent_mut(t, "hermes")["install"]["mcp"]["inherits_environment"] = json!(true)
    });
    let inherits_and_a_variable = problems_after(|t| {
        agent_mut(t, "kimi-code")["install"]["mcp"]["placeholder"] =
            json!("${AI_COUNCIL_API_TOKEN}")
    });
    let inherits_not_a_boolean = problems_after(|t| {
        agent_mut(t, "antigravity")["install"]["mcp"]["inherits_environment"] = json!("yes")
    });
    for (agent, found) in [
        ("hermes", http_inherits),
        ("kimi-code", inherits_and_a_variable),
        ("antigravity", inherits_not_a_boolean),
    ] {
        assert!(
            names(&found, agent, &["install: mcp", "inherits_environment"]),
            "{agent}: {found:?}"
        );
    }
}

#[test]
fn a_trust_the_engine_cannot_write_is_named() {
    for (id, broken) in [
        (
            "grok-build",
            json!({"format": "toml", "key": ["permission", "rules"], "item": "a string"}),
        ),
        (
            "grok-build",
            json!({"format": "toml", "key": [], "item": {"tool": "mcp"}}),
        ),
        (
            "antigravity",
            json!({"format": "json", "key": ["permissions", "allow"], "item": "x"}),
        ),
        (
            "antigravity",
            json!({"format": "yaml", "place": "~/x", "key": ["a"], "item": "x"}),
        ),
    ] {
        let found = problems_after(|table| {
            agent_mut(table, id)["install"]["mcp"]["trust"] = broken.clone();
        });
        assert!(
            names(&found, id, &["mcp trust"]),
            "{id} {broken}: {found:?}"
        );
    }
}

/// A Cordis plugin is loaded by a row of the patch layer the registry names, and only such a plugin
/// names one: a plugin whose agent loads it from its own directory (pi) has no patch to write.
#[test]
fn a_cordis_plugin_names_the_patch_whose_row_loads_it_and_no_other_plugin_does() {
    let without = problems_after(|t| {
        agent_mut(t, "deepseek-harness")["install"]["hooks"]
            .as_object_mut()
            .unwrap()
            .remove("patch");
    });
    assert!(
        names(&without, "deepseek-harness", &["install", "hooks", "patch"]),
        "{without:?}"
    );
    let stray = problems_after(|t| {
        agent_mut(t, "pi")["install"]["hooks"]["patch"] = json!("~/.pi/agent/patch.yml");
    });
    assert!(
        names(&stray, "pi", &["install", "hooks", "patch"]),
        "{stray:?}"
    );
}
