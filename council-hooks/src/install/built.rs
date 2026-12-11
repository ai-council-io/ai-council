//! Which build of the hook program performed an install, and when it was made (HK-7.50).
//!
//! "Codex: 4 of 8 of Council's functions work" is a number the INSTALLED program computed, and the
//! person reads it to decide whether to run the installer again. It has to say which program produced
//! it: the build the loader prepared now, or one from two days ago that the checkout has moved past
//! (measured 2026-12-11 — the second, silently).
//!
//! The time is the one on the build itself, read before it is copied into place: link mode builds
//! `council-hooks/target/release/council-hooks` with cargo, and the download road's loader unpacks
//! the archive's builds with `tar`, which keeps the time the release build was made at. The copy put
//! in place carries the time of the install instead, so it is never the one asked.
//!
//! What it cannot say: an archive-made build has no working copy, and the field is empty there. "The
//! checkout moved" is a comparison of file times, so a file rewritten with the same content counts
//! as a change, and a press of the installer whose `cargo build` relinked nothing keeps the earlier
//! time — both are the honest answer to "is the program older than this checkout", which is the
//! question asked.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::SystemTime;

use time::format_description::FormatItem;
use time::macros::format_description;
use time::OffsetDateTime;

use crate::git;

const STAMP: &[FormatItem<'static>] =
    format_description!("[year]-[month]-[day]T[hour]:[minute]:[second]Z");
/// What a change to which needs a new build: the crate's own files, beside its sources.
const CRATE_FILES: [&str; 2] = ["Cargo.toml", "Cargo.lock"];

/// The build that is running this install.
pub struct Built {
    /// When it was built, ISO-8601 UTC; empty when the time cannot be read.
    pub at: String,
    /// The checkout it was built from: the short commit, and whether that checkout has changes of
    /// its own; empty when it was not built from one (an archive build). Empty therefore means the
    /// archive road, and every reader may take it so.
    pub working_copy: String,
    /// The checkout holds a source newer than the build — the program predates it.
    pub stale: bool,
}

/// `checkout` is the working copy the hooks are linked to, when the install comes from one.
pub fn of(checkout: Option<&Path>) -> Built {
    let made = fs::metadata(std::env::current_exe().unwrap_or_default())
        .and_then(|build| build.modified())
        .ok();
    let at = made.and_then(stamp).unwrap_or_default();
    let Some(checkout) = checkout else {
        return Built {
            at,
            working_copy: String::new(),
            stale: false,
        };
    };
    Built {
        working_copy: working_copy(checkout),
        stale: made.is_some_and(|made| newer_than(newest_source(checkout), made)),
        at,
    }
}

/// The commit the checkout is on, and whether it has changes in the crate; one field, because a
/// person reads them together and an empty field has to mean "not a checkout" to every reader.
fn working_copy(checkout: &Path) -> String {
    let head = git::run(checkout, &["rev-parse", "--short", "HEAD"]).unwrap_or_default();
    let head = head.trim();
    if head.is_empty() {
        return String::new();
    }
    let dirty = git::run(
        checkout,
        &[
            "status",
            "--porcelain",
            "--untracked-files=no",
            "--",
            "council-hooks",
        ],
    )
    .is_some_and(|said| !said.trim().is_empty());
    match dirty {
        true => format!("{head}, with uncommitted changes"),
        false => head.to_owned(),
    }
}

/// The newest of the crate's sources — what a build is made of — or `None` when there is no crate
/// beside the scripts (then there is nothing for the program to be older than).
fn newest_source(checkout: &Path) -> Option<SystemTime> {
    let crate_dir = checkout.join("council-hooks");
    let named = CRATE_FILES.iter().map(|name| crate_dir.join(name));
    named
        .chain(walk(&crate_dir.join("src"), 0))
        .filter_map(|file| fs::metadata(file).and_then(|meta| meta.modified()).ok())
        .max()
}

/// Every file under `dir`, `deep` directories down: a crate's sources, and no deeper than a crate
/// keeps them — the walk is bounded so a link into something else cannot become a filesystem sweep.
fn walk(dir: &Path, deep: usize) -> Vec<PathBuf> {
    if deep > 8 {
        return Vec::new();
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut files = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        match path.is_dir() {
            true => files.extend(walk(&path, deep + 1)),
            false => files.push(path),
        }
    }
    files
}

fn newer_than(source: Option<SystemTime>, build: SystemTime) -> bool {
    source.is_some_and(|source| source > build)
}

fn stamp(at: SystemTime) -> Option<String> {
    OffsetDateTime::from(at).format(STAMP).ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    /// A crate beside the scripts, in a directory of its own that is no git checkout. `name` keeps
    /// two tests running at once out of each other's directory.
    fn tree_with_sources(name: &str) -> (PathBuf, SystemTime) {
        let dir = std::env::temp_dir().join(format!("built-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("council-hooks/src/install/deeper")).unwrap();
        let source = dir.join("council-hooks/src/install/deeper/mod.rs");
        fs::write(&source, "fn main() {}\n").unwrap();
        let newest = fs::metadata(&source).unwrap().modified().unwrap();
        (dir, newest)
    }

    #[test]
    fn the_newest_source_decides_whether_the_checkout_moved_past_the_build() {
        let (dir, newest) = tree_with_sources("sources");
        assert_eq!(
            newest_source(&dir),
            Some(newest),
            "the walk found the deepest source"
        );
        assert!(!newer_than(
            newest_source(&dir),
            newest + Duration::from_secs(60)
        ));
        assert!(newer_than(
            newest_source(&dir),
            newest - Duration::from_secs(60)
        ));
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_directory_that_is_no_checkout_names_no_working_copy() {
        let (dir, _) = tree_with_sources("checkout");
        let built = of(Some(&dir));
        assert_eq!(built.working_copy, "");
        assert!(
            built.at.len() == 20 || built.at.is_empty(),
            "stamped as {} — {}",
            built.at,
            built.at.len()
        );
        fs::remove_dir_all(&dir).unwrap();
    }

    /// `git <args>` in `dir`, as a person's own git would be called; a failure is the test's.
    fn git(dir: &Path, args: &[&str]) {
        let done = std::process::Command::new("git")
            .args(["-c", "user.email=t@example.test", "-c", "user.name=t"])
            .args(args)
            .current_dir(dir)
            .output()
            .expect("git is what a checkout needs");
        assert!(
            done.status.success(),
            "{args:?}: {}",
            String::from_utf8_lossy(&done.stderr)
        );
    }

    /// A real checkout: the commit it is on, and the mark that it has moved since that commit.
    #[test]
    fn a_real_checkout_names_its_commit_and_marks_what_it_has_not_committed() {
        let (dir, _) = tree_with_sources("checkout-git");
        git(&dir, &["init", "--quiet", "--initial-branch=main", "."]);
        git(&dir, &["add", "."]);
        git(&dir, &["commit", "--quiet", "-m", "a crate"]);
        let committed = of(Some(&dir)).working_copy;
        assert_eq!(
            committed.len(),
            7,
            "{committed} is a short commit and nothing else"
        );
        assert!(
            committed.chars().all(|c| c.is_ascii_hexdigit()),
            "{committed}"
        );
        let source = dir.join("council-hooks/src/install/deeper/mod.rs");
        fs::write(&source, "fn changed() {}\n").unwrap();
        assert_eq!(
            of(Some(&dir)).working_copy,
            format!("{committed}, with uncommitted changes")
        );
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn an_archive_build_names_no_working_copy_and_is_never_older_than_one() {
        let built = of(None);
        assert_eq!(built.working_copy, "");
        assert!(!built.stale);
    }
}
