//! HK invariant 10: one logic for every agent. A hook module works on the common model of events
//! (`council_hooks::event`) and reaches an agent only through `council_hooks::hook::Hook`; it never
//! names an adapter. The population is derived, not listed: the hooks are the non-service rows of
//! `cli::SUBCOMMANDS`, the adapters are the files of `src/adapters/`.
//!
//! What it does not see: an adapter reached through a re-export or a macro defined elsewhere.

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::cli::SUBCOMMANDS;
use regex::Regex;

fn src() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("src")
}

fn adapter_modules() -> Vec<String> {
    let mut names: Vec<String> = fs::read_dir(src().join("adapters"))
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .filter(|path| path.extension().is_some_and(|ext| ext == "rs"))
        .map(|path| path.file_stem().unwrap().to_string_lossy().into_owned())
        .filter(|name| name != "mod")
        .collect();
    names.sort();
    assert!(
        names.contains(&"claude".to_owned()),
        "the scan found no adapter: {names:?}"
    );
    names
}

fn hook_files() -> Vec<PathBuf> {
    fs::read_dir(src().join("hooks"))
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .filter(|path| path.extension().is_some_and(|ext| ext == "rs"))
        .collect()
}

#[test]
fn every_hook_lives_where_this_gate_reads() {
    let hooks: Vec<&str> = SUBCOMMANDS
        .iter()
        .filter(|subcommand| subcommand.is_hook())
        .map(|subcommand| subcommand.name)
        .collect();
    assert!(!hooks.is_empty(), "the table carries no hook");
    for name in hooks {
        let file = src()
            .join("hooks")
            .join(format!("{}.rs", name.replace('-', "_")));
        assert!(
            file.is_file(),
            "hook {name} is not in {} — a hook outside src/hooks/ escapes this gate",
            file.display()
        );
    }
}

#[test]
fn no_hook_module_names_an_adapter() {
    let mut names = adapter_modules();
    names.push("adapters".to_owned());
    let pattern = Regex::new(&format!(r"\b({})\s*::", names.join("|"))).unwrap();
    let files = hook_files();
    assert!(!files.is_empty());
    for file in files {
        let text = fs::read_to_string(&file).unwrap();
        let found: Vec<&str> = pattern.find_iter(&text).map(|m| m.as_str()).collect();
        assert!(
            found.is_empty(),
            "{} names an adapter ({found:?}); a hook reads its agent through hook::Hook only",
            file.display()
        );
    }
}
