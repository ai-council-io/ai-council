//! The program's subcommands as an agent or a person meets them.

mod support;

use serde_json::Value;
use support::{stdout, Sandbox};

#[test]
fn an_unknown_subcommand_exits_1_never_the_2_that_blocks_a_call() {
    let sandbox = Sandbox::new();
    for args in [&["no-such-hook"][..], &[][..]] {
        let output = sandbox.program(args);
        assert_eq!(output.status.code(), Some(1), "args {args:?}");
        assert!(String::from_utf8_lossy(&output.stderr).contains("usage: council-hooks"));
    }
}

#[test]
fn describe_lists_the_hooks_the_table_dispatches() {
    let sandbox = Sandbox::new();
    let answer: Value = serde_json::from_str(&stdout(&sandbox.program(&["describe"]))).unwrap();
    let hooks = answer["hooks"].as_array().expect("a list of hooks");
    let table: Vec<&str> = council_hooks::cli::SUBCOMMANDS
        .iter()
        .filter(|subcommand| subcommand.is_hook())
        .map(|subcommand| subcommand.name)
        .collect();
    let listed: Vec<&str> = hooks
        .iter()
        .filter_map(|hook| hook["name"].as_str())
        .collect();
    assert_eq!(listed, table);
}

/// What a hook may wait on its way, as `describe` says it: an injected hook whose module starts a
/// budget or bounds a child declares that allowance (`waits_s`), so the installer's gate can hold it
/// under the timeout the registration gives (`tests/unit/test_hooks/test_hook_discipline.py`).
/// A hook that waits and declares nothing would be judged by nobody — the bash gate's
/// `hook_budget` check, carried over (HK-3.5). The population is the modules, read off the source.
#[test]
fn every_hook_that_waits_says_how_long() {
    let sandbox = Sandbox::new();
    let answer: Value = serde_json::from_str(&stdout(&sandbox.program(&["describe"]))).unwrap();
    let src = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("src/hooks");
    let waiting = answer["hooks"]
        .as_array()
        .expect("a list of hooks")
        .iter()
        .filter(|hook| judge_allowance(hook, &src))
        .count();
    assert!(
        waiting >= 8,
        "control: the context, gate and delivery hooks all wait ({waiting})"
    );
}

/// Whether `hook` is an injected hook that waits — and, either way, that what it declares is what
/// its module does.
fn judge_allowance(hook: &Value, src: &std::path::Path) -> bool {
    let name = hook["name"].as_str().unwrap();
    let module = std::fs::read_to_string(src.join(format!("{}.rs", name.replace('-', "_"))))
        .unwrap_or_else(|why| panic!("hook {name}: its module: {why}"));
    let waits = module.contains("Budget::from_start(") || module.contains("output_within(");
    let declared = hook["waits_s"].as_u64();
    if hook["mode"] == "fire-and-forget" {
        assert_eq!(
            declared, None,
            "{name}: a detached hook has nothing to wait for"
        );
        return false;
    }
    if waits {
        assert!(
            declared.is_some_and(|s| s >= 1),
            "{name} waits and declares no allowance: {hook}"
        );
    } else {
        assert_eq!(
            declared, None,
            "{name} declares an allowance it never spends"
        );
    }
    waits
}

#[test]
fn version_names_the_target_it_was_built_for() {
    let sandbox = Sandbox::new();
    let output = stdout(&sandbox.program(&["version"]));
    assert!(output.starts_with("council-hooks "), "{output}");
    let target = env!("COUNCIL_HOOKS_TARGET");
    assert!(
        !target.is_empty() && output.trim_end().ends_with(target),
        "{output}"
    );
}
