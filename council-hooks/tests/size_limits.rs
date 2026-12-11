//! L8's limit for a class — 500 lines — has no clippy lint, so a source file over 500 lines fails
//! here, as a class over 500 lines fails the size ratchet. Functions are held by clippy itself
//! (the `[lints.clippy]` table in Cargo.toml and the thresholds in clippy.toml).
//!
//! What it does not do: count methods per type (L8's other class limit) or measure test files,
//! which the ratchet leaves out too.

use std::fs;
use std::path::{Path, PathBuf};

const MAX_LINES: usize = 500;

fn rust_files(dir: &Path, found: &mut Vec<PathBuf>) {
    for entry in fs::read_dir(dir).unwrap() {
        let path = entry.unwrap().path();
        if path.is_dir() {
            rust_files(&path, found);
        } else if path.extension().is_some_and(|ext| ext == "rs") {
            found.push(path);
        }
    }
}

#[test]
fn no_source_file_is_longer_than_a_class_may_be() {
    let mut files = Vec::new();
    rust_files(
        &Path::new(env!("CARGO_MANIFEST_DIR")).join("src"),
        &mut files,
    );
    assert!(
        files.len() > 5,
        "control: the walk found the sources, got {files:?}"
    );
    let too_long: Vec<String> = files
        .iter()
        .filter_map(|file| {
            let lines = fs::read_to_string(file).unwrap().lines().count();
            (lines > MAX_LINES).then(|| format!("{} has {lines} lines", file.display()))
        })
        .collect();
    assert!(too_long.is_empty(), "split these: {too_long:?}");
}
