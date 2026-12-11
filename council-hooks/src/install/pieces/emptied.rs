//! The directories Council's pieces wrote in, once an uninstall took their files out: each one the
//! takeout left empty goes, from the file up, so the agent's directories look as they did before the
//! install — no empty `skills`, `steering` or `settings` of Council's making (defect 5a6f4911).
//!
//! Only what the takeout emptied: a path is followed up only when it was there before its piece was
//! taken out and is gone after (`present`, then `take_out`), so the uninstall of an agent Council
//! never went into touches nothing. `remove_dir` takes only an empty directory, never what is in one.
//!
//! Never taken: HOME; a directory directly in HOME, unless it is the agent's own — a directory of
//! `detect.dirs`, or one above such a directory (Cline's `~/.cline` above `~/.cline/data`); the roots
//! of settings (`XDG_CONFIG_HOME` or `~/.config`, `APPDATA`, `LOCALAPPDATA`); Council's hooks root;
//! anything outside HOME and outside the agent's own directories.
//!
//! What it does not know: whether an emptied directory was the person's before the install. An
//! empty directory of theirs that Council put a file in goes with that file.

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::Value;

use crate::agents_here::resolve;
use crate::env::Env;
use crate::places::Places;

/// What an uninstall may take out of the directories above an agent's pieces.
pub struct Keep {
    home: Option<PathBuf>,
    /// The agent's own directories (`detect.dirs`).
    own: Vec<PathBuf>,
    /// Directories that stay, empty or not.
    roots: Vec<PathBuf>,
}

impl Keep {
    pub fn of(env: &Env, record: &Value) -> Self {
        let os = std::env::consts::OS;
        let dirs = record["detect"]["dirs"].as_array().map(Vec::as_slice);
        let own = dirs
            .unwrap_or_default()
            .iter()
            .filter_map(|dir| resolve(dir.get("place").unwrap_or(dir), env, os))
            .collect();
        let home = env.home().map(PathBuf::from);
        let config = env
            .get("XDG_CONFIG_HOME")
            .map(PathBuf::from)
            .or_else(|| home.as_ref().map(|home| home.join(".config")));
        let mut roots: Vec<PathBuf> = ["APPDATA", "LOCALAPPDATA"]
            .into_iter()
            .filter_map(|name| env.get(name).map(PathBuf::from))
            .collect();
        roots.extend(config);
        roots.push(Places::resolve(env).hooks_root);
        Self { home, own, roots }
    }

    /// Whether `dir`, once empty, is the uninstall's to take out.
    fn may_take(&self, dir: &Path) -> bool {
        if self.roots.iter().any(|root| root == dir) || self.home.as_deref() == Some(dir) {
            return false;
        }
        let own = self.own.iter().any(|own| dir.starts_with(own));
        let in_home = self
            .home
            .as_deref()
            .is_some_and(|home| dir.starts_with(home));
        if !own && !in_home {
            return false;
        }
        let directly_in_home = dir
            .parent()
            .is_some_and(|up| Some(up) == self.home.as_deref());
        !directly_in_home || self.own.iter().any(|own| own.starts_with(dir))
    }
}

/// The paths of `paths` there are now.
pub fn present(paths: Vec<PathBuf>) -> Vec<PathBuf> {
    paths
        .into_iter()
        .filter(|path| fs::symlink_metadata(path).is_ok())
        .collect()
}

/// For each of `were` that is gone, the directories above it that are empty now, from the nearest up.
pub fn take_out(were: &[PathBuf], keep: &Keep) {
    for path in were
        .iter()
        .filter(|path| fs::symlink_metadata(path).is_err())
    {
        let mut at = path.parent();
        while let Some(dir) = at.filter(|dir| keep.may_take(dir)) {
            if dir.exists() && fs::remove_dir(dir).is_err() {
                break;
            }
            at = dir.parent();
        }
    }
}
