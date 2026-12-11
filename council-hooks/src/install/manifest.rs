//! What a download install had put in the hook package, file by file, and which of those files a
//! person changed since. The tarball is the source of truth for the code, so an update replaces the
//! package whole — but a file whose sha256 differs from the manifest the previous install recorded
//! was edited here: it is copied aside and named in the notice `council-hooks update-notice` prints at
//! the next prompt. Content is hashed, not mtime: a re-extracted identical file is not an edit.
//!
//! What it does not do: notice a file the person deleted, or one they added — only files the package
//! still has and the manifest names are compared.

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

use ring::digest;
use serde_json::Value;
use time::macros::format_description;
use time::OffsetDateTime;

use super::archive::hex;
use super::files::write_replacing;
use super::tree::{NOTICE, PACKAGE, STATE};

/// Every file of the package by its path from the hooks root (`/`-separated) and its sha256 —
/// without bytecode, and without following or recording links.
pub fn of_package(root: &Path) -> BTreeMap<String, String> {
    let mut files = BTreeMap::new();
    walk(&root.join(PACKAGE), &format!("{PACKAGE}/"), &mut files);
    files
}

fn walk(dir: &Path, prefix: &str, files: &mut BTreeMap<String, String>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        let Ok(kind) = entry.file_type() else {
            continue;
        };
        if kind.is_dir() && name != "__pycache__" {
            walk(&entry.path(), &format!("{prefix}{name}/"), files);
        } else if kind.is_file() && !name.ends_with(".pyc") {
            if let Ok(body) = fs::read(entry.path()) {
                let sum = hex(digest::digest(&digest::SHA256, &body).as_ref());
                files.insert(format!("{prefix}{name}"), sum);
            }
        }
    }
}

/// Before the package is replaced: copy aside every file a person edited, and say so.
pub fn keep_edited(root: &Path) -> Result<(), String> {
    if !root.join(PACKAGE).is_dir() {
        return Ok(());
    }
    let Some(recorded) = recorded_files(root) else {
        println!(
            "[info] no file manifest from the previous install — local edits, if any, \
             cannot be told apart from upstream changes this once"
        );
        return Ok(());
    };
    let edited: Vec<String> = of_package(root)
        .into_iter()
        .filter(|(path, sum)| recorded.get(path).and_then(Value::as_str) != Some(sum))
        .map(|(path, _)| path)
        .collect();
    if edited.is_empty() {
        return Ok(());
    }
    let keep = root.join(format!(".ai-council-hooks-edited-{}", stamp()));
    for path in &edited {
        copy_aside(root, &keep, path)?;
    }
    write_replacing(&root.join(NOTICE), notice(&edited, &keep).as_bytes())?;
    println!(
        "[warn] {} locally edited hook file(s) replaced; copies in {}",
        edited.len(),
        keep.display()
    );
    Ok(())
}

fn recorded_files(root: &Path) -> Option<serde_json::Map<String, Value>> {
    let text = fs::read_to_string(root.join(STATE)).ok()?;
    let doc: Value = serde_json::from_str(&text).ok()?;
    doc.get("files")?.as_object().cloned()
}

fn copy_aside(root: &Path, keep: &Path, path: &str) -> Result<(), String> {
    let to = keep.join(path);
    let copied = to
        .parent()
        .map_or(Ok(()), fs::create_dir_all)
        .and_then(|()| fs::copy(root.join(path), &to));
    copied.map(|_| ()).map_err(|error| {
        format!(
            "could not keep your edited {path} in {}: {error}",
            keep.display()
        )
    })
}

fn notice(edited: &[String], keep: &Path) -> String {
    let listed: Vec<String> = edited.iter().map(|path| format!("  - {path}")).collect();
    format!(
        "AI Council hooks update replaced {} file(s) you had edited locally:\n{}\n\
         Your versions are kept (not executed) under {}/ — diff them against the new package and \
         re-apply what you still need. To keep local changes across updates, run the hooks from your \
         own checkout in link mode: bash <checkout>/scripts/install-hooks.sh\n",
        edited.len(),
        listed.join("\n"),
        keep.display()
    )
}

fn stamp() -> String {
    let shape = format_description!("[year][month][day]T[hour][minute][second]Z");
    OffsetDateTime::now_utc().format(shape).unwrap_or_default()
}

/// The moment of the install, as the state file records it.
pub fn installed_at() -> String {
    let shape = format_description!("[year]-[month]-[day]T[hour]:[minute]:[second]Z");
    OffsetDateTime::now_utc().format(shape).unwrap_or_default()
}
