//! The hooks archive (`/agent/ai-council-hooks.tar.gz`): its digest, which is the installed version
//! self-update compares, and its contents, unpacked into the hooks root.
//!
//! Every entry is checked before anything is changed: one that names a place outside the hooks root
//! (`..`, an absolute path) refuses the whole archive, where `tar` would have skipped or written it.

use std::fs::File;
use std::io::Read;
use std::path::{Component, Path};

use flate2::read::GzDecoder;
use ring::digest;

fn open(archive: &Path) -> Result<tar::Archive<GzDecoder<File>>, String> {
    let file = File::open(archive).map_err(|error| {
        format!(
            "could not open the hooks archive {}: {error}",
            archive.display()
        )
    })?;
    Ok(tar::Archive::new(GzDecoder::new(file)))
}

fn unreadable(archive: &Path, error: impl std::fmt::Display) -> String {
    format!(
        "the hooks archive {} could not be read: {error}",
        archive.display()
    )
}

/// Every entry stays inside the directory it is unpacked into.
pub fn check(archive: &Path) -> Result<(), String> {
    let mut tar = open(archive)?;
    for entry in tar.entries().map_err(|error| unreadable(archive, error))? {
        let entry = entry.map_err(|error| unreadable(archive, error))?;
        let path = entry.path().map_err(|error| unreadable(archive, error))?;
        let inside = path
            .components()
            .all(|part| matches!(part, Component::Normal(_) | Component::CurDir));
        if !inside {
            return Err(format!(
                "the hooks archive {} names {}, outside the hooks directory; nothing was changed",
                archive.display(),
                path.display()
            ));
        }
    }
    Ok(())
}

/// The build the archive carries for `platform` (`ai-council-builds/<platform>/council-hooks*`),
/// written to `dest`; false when it carries none. Nothing else is unpacked.
pub fn extract_build(archive: &Path, platform: &str, dest: &Path) -> Result<bool, String> {
    let wanted: std::path::PathBuf = ["ai-council-builds", platform].iter().collect();
    let mut tar = open(archive)?;
    for entry in tar.entries().map_err(|error| unreadable(archive, error))? {
        let mut entry = entry.map_err(|error| unreadable(archive, error))?;
        let path: std::path::PathBuf = entry
            .path()
            .map_err(|error| unreadable(archive, error))?
            .components()
            .filter(|part| !matches!(part, Component::CurDir))
            .collect();
        let named = path
            .file_name()
            .is_some_and(|name| name.to_string_lossy().starts_with("council-hooks"));
        if named && path.parent() == Some(wanted.as_path()) && entry.header().entry_type().is_file()
        {
            let mut out = File::create(dest)
                .map_err(|error| format!("could not write {}: {error}", dest.display()))?;
            std::io::copy(&mut entry, &mut out).map_err(|error| unreadable(archive, error))?;
            return Ok(true);
        }
    }
    Ok(false)
}

/// The names the archive puts directly in the directory it is unpacked into, sorted, each once.
pub fn top_level(archive: &Path) -> Result<Vec<String>, String> {
    let mut tar = open(archive)?;
    let mut names = std::collections::BTreeSet::new();
    for entry in tar.entries().map_err(|error| unreadable(archive, error))? {
        let entry = entry.map_err(|error| unreadable(archive, error))?;
        let path = entry.path().map_err(|error| unreadable(archive, error))?;
        let first = path.components().find_map(|part| match part {
            Component::Normal(name) => Some(name.to_string_lossy().into_owned()),
            _ => None,
        });
        names.extend(first);
    }
    Ok(names.into_iter().collect())
}

/// `tar xzf archive -C root`.
pub fn unpack(archive: &Path, root: &Path) -> Result<(), String> {
    let mut tar = open(archive)?;
    tar.set_preserve_mtime(true);
    tar.unpack(root).map_err(|error| {
        format!(
            "the hooks archive {} could not be unpacked into {}: {error}",
            archive.display(),
            root.display()
        )
    })
}

/// The archive's sha256 in hex — what `/agent/ai-council-hooks.tar.gz.sha256` advertises.
pub fn sha256_hex(archive: &Path) -> Result<String, String> {
    let mut file = File::open(archive)
        .map_err(|error| format!("could not read {}: {error}", archive.display()))?;
    let mut context = digest::Context::new(&digest::SHA256);
    let mut buffer = vec![0u8; 64 * 1024];
    loop {
        let read = file
            .read(&mut buffer)
            .map_err(|error| format!("could not read {}: {error}", archive.display()))?;
        if read == 0 {
            break;
        }
        context.update(&buffer[..read]);
    }
    Ok(hex(context.finish().as_ref()))
}

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}
