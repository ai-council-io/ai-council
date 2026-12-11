//! `install --uninstall`: every target the registry has takes out its own, whether or not its agent
//! is still here — an agent removed since the install may have left its files behind —, so does the
//! target of every agent Council no longer supports (`retired-agents.json`), and then
//! Council's own tree leaves the hooks root. What is Council's there has three producers, and each
//! names its own: the program's files and packages are named `ai-council-*` / `.ai-council-*`; what
//! the hooks archive put beside the packages is recorded by the install that unpacked it (`unpacked`
//! of the state file); the self-update's files are named by that hook (`self_update::is_own_file`).
//! Copies of hooks a person had edited (`.ai-council-hooks-edited-*`) are theirs and stay; nothing
//! else there is touched.
//!
//! An install made before the state recorded `unpacked` cannot say what its archive put there: the
//! person is told that such files may be left, and nothing is guessed.
//!
//! On Windows a running `.exe` cannot be deleted but can be renamed (measured 2026-11-26), so the
//! program running this uninstall from Council's tree first moves itself to `%TEMP%` and says so.
//!
//! What it does not do: delete that moved file — it is still running; the person is told where it
//! is. A rename across volumes (a `%TEMP%` on another drive) fails, and then the program's directory
//! is named as left.

use std::fs;
use std::path::{Path, PathBuf};

use super::targets::{self, Step};
use super::Run;
use crate::env::Env;
use crate::hooks::self_update;
use crate::install::files::remove_any;
use crate::install::tree;
use crate::places::Places;

pub fn run(env: &Env, run: &Run) -> i32 {
    let retired = targets::retired()
        .into_iter()
        .map(|(id, name, _)| (id, name));
    for (id, name) in targets::every_target().into_iter().chain(retired) {
        targets::target(env, run, &id, &name, &Step::Uninstall);
    }
    let root = Places::resolve(env).hooks_root;
    #[cfg(windows)]
    move_running_program_out(&root);
    tree(&root);
    println!();
    println!(
        "Done: AI Council is out of this machine's agents. Sessions already running keep what"
    );
    println!("they loaded until they are restarted.");
    0
}

fn tree(root: &Path) {
    let mut removed = 0;
    let unpacked = tree::unpacked_by_the_install(root);
    if unpacked.is_none() && root.join(tree::STATE).is_file() && !link_mode(root) {
        eprintln!(
            "[warn] this install did not record what its archive put beside the packages: files it \
             unpacked may be left in {}",
            root.display()
        );
    }
    for entry in council_entries(root, &unpacked.unwrap_or_default()) {
        let name = entry.file_name().unwrap_or_default().to_string_lossy();
        if name.starts_with(".ai-council-hooks-edited-") {
            println!("[keep] {} — your edited hooks, kept", entry.display());
            continue;
        }
        match remove(&entry) {
            Ok(()) => removed += 1,
            Err(error) => eprintln!("[warn] {} was left: {error}", entry.display()),
        }
    }
    println!(
        "[ok] Council's tree: {removed} entries removed from {}",
        root.display()
    );
}

/// What is Council's in `root`: named so, unpacked by the install, or the self-update's — plain names
/// first, then dotted, each in name order.
fn council_entries(root: &Path, unpacked: &[String]) -> Vec<PathBuf> {
    let councils = |name: &String| {
        name.starts_with("ai-council-")
            || name.starts_with(".ai-council-")
            || unpacked.contains(name)
            || self_update::is_own_file(name)
    };
    let mut names: Vec<String> = fs::read_dir(root)
        .map(|dir| {
            dir.flatten()
                .map(|entry| entry.file_name().to_string_lossy().into_owned())
                .filter(councils)
                .collect()
        })
        .unwrap_or_default();
    names.sort_by_key(|name| (name.starts_with('.'), name.clone()));
    names.into_iter().map(|name| root.join(name)).collect()
}

/// A link-mode install unpacks no archive, so it has nothing to record.
fn link_mode(root: &Path) -> bool {
    fs::read_to_string(root.join(tree::STATE))
        .ok()
        .and_then(|text| serde_json::from_str::<serde_json::Value>(&text).ok())
        .is_some_and(|state| state["mode"] == "link")
}

/// A link is removed as a link, never followed: in link mode the packages point into a checkout
/// (a junction on Windows, which `remove_any` takes out as a directory link).
fn remove(path: &Path) -> Result<(), String> {
    remove_any(path)
}

/// This program out of `root` into `%TEMP%`, when it runs from there.
#[cfg(windows)]
fn move_running_program_out(root: &Path) {
    let Ok(running) = std::env::current_exe() else {
        return;
    };
    if !running.starts_with(root) {
        return;
    }
    let moved =
        std::env::temp_dir().join(format!("council-hooks.removed.{}.exe", std::process::id()));
    match fs::rename(&running, &moved) {
        Ok(()) => println!(
            "[ok] Windows does not let a running program delete itself, so this one moved to {}: \
             delete that file once this window is closed",
            moved.display()
        ),
        Err(error) => eprintln!(
            "[warn] {} could not move out of Council's tree ({error}); delete {} once this window is closed",
            running.display(),
            running.parent().unwrap_or(root).display()
        ),
    }
}
