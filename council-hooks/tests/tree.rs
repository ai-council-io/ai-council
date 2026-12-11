//! What `knowledge-tree` reads of a working tree (`council_hooks::tree`), on real git: the ceilings
//! a reading stops at and says so, a working copy too large to fingerprint, a directory git cannot
//! read, and which of the project's repositories names the default branch. Whether HEAD was ahead
//! is held end to end, through the gateway's model, by
//! `tests/unit/test_hooks/test_a_knowledge_tree_says_whether_head_was_ahead_of_the_default.py`.

use std::fs;
use std::path::Path;
use std::process::Command;

use council_hooks::tree;
use serde_json::{json, Value};

fn git(dir: &Path, args: &[&str]) {
    let done = Command::new("git")
        .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
        .arg(dir)
        .args(args)
        .output()
        .unwrap();
    assert!(done.status.success(), "git {args:?}");
}

fn repository() -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    git(dir.path(), &["init", "-q", "-b", "main"]);
    fs::write(dir.path().join("kept.txt"), "kept\n").unwrap();
    git(dir.path(), &["add", "."]);
    git(dir.path(), &["commit", "-q", "-m", "first"]);
    dir
}

#[test]
fn a_reading_stops_at_its_path_ceiling_and_says_so() {
    let dir = repository();
    for i in 0..=tree::MAX_DIRTY_PATHS {
        fs::write(dir.path().join(format!("f{i}")), "x").unwrap();
    }
    let reading = tree::read(dir.path());
    assert_eq!(
        reading["dirty"].as_array().unwrap().len(),
        tree::MAX_DIRTY_PATHS
    );
    assert_eq!(reading["truncated"], true);
}

#[test]
fn a_reading_stops_at_its_body_ceiling_before_the_path_ceiling() {
    let dir = repository();
    let long = "n".repeat(100);
    for i in 0..1_900 {
        fs::write(dir.path().join(format!("{long}{i:04}")), "x").unwrap();
    }
    let reading = tree::read(dir.path());
    let kept = reading["dirty"].as_array().unwrap().len();
    // Each path counts its length and 48 more: 152 bytes here, so 256 KB holds 1 724 of them.
    assert_eq!(kept, tree::MAX_BODY_BYTES / (104 + 48));
    assert_eq!(reading["truncated"], true);
}

#[test]
fn a_working_copy_too_large_is_dirty_and_unmeasured() {
    let dir = repository();
    let size = usize::try_from(tree::MAX_FILE_BYTES).unwrap() + 1;
    fs::write(dir.path().join("big.bin"), "a\n".repeat(size / 2 + 1)).unwrap();
    fs::write(dir.path().join("kept.txt"), "edited\n").unwrap();
    let reading = tree::read(dir.path());
    let mut dirty: Vec<&str> = reading["dirty"]
        .as_array()
        .unwrap()
        .iter()
        .map(|p| p.as_str().unwrap())
        .collect();
    dirty.sort_unstable();
    assert_eq!(dirty, ["big.bin", "kept.txt"]);
    let prints = reading["fingerprints"].as_object().unwrap();
    assert!(prints.contains_key("kept.txt") && !prints.contains_key("big.bin"));
}

#[test]
fn a_directory_git_cannot_read_is_unknown_not_clean() {
    let dir = tempfile::tempdir().unwrap();
    assert_eq!(tree::read(dir.path()), json!({"state": "unknown"}));
    assert_eq!(
        tree::read(&dir.path().join("missing")),
        json!({"state": "unknown"})
    );
}

/// (the tree's root, the project's repositories, the default branch Council names for that tree).
fn naming_cases() -> Vec<(&'static str, Value, &'static str)> {
    vec![
        (
            "/w/anything",
            json!([{"name": "x", "default_branch": "main"}]),
            "main",
        ),
        (
            "/w/ai_council",
            json!([{"name": "ai-council", "default_branch": "stable"}, {"name": "o", "default_branch": "main"}]),
            "stable",
        ),
        (
            "/w/svc",
            json!([{"name": "a", "default_branch": "main"}, {"name": "b", "local_path": "/projects/svc", "default_branch": "dev"}]),
            "dev",
        ),
        (
            "/w/unknown",
            json!([{"name": "a", "default_branch": "main"}, {"name": "b", "default_branch": "dev"}]),
            "",
        ),
        ("/w/a", json!([]), ""),
    ]
}

#[test]
fn the_default_branch_is_the_one_council_names_for_this_tree() {
    for (root, rows, wanted) in naming_cases() {
        let rows = rows.as_array().unwrap().clone();
        assert_eq!(tree::default_branch_of(root, &rows), wanted, "{root}");
    }
}
