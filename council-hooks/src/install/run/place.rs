//! The program puts itself in place as `<hooks root>/ai-council-bin/council-hooks[.exe]`: a copy of
//! the running build under a temporary name in that same directory must answer `version` there (a
//! home mounted noexec fails here, not in the directory the loader staged the build in), and only
//! then is it renamed over the program an earlier install left — a hook running the old one never
//! meets half a file. A machine where the copy cannot run is refused in words, with nothing of
//! Council written (HK-D8); the program an earlier install left stays as it was.
//!
//! On Windows the temporary name ends in `.exe`: Windows runs nothing else. And Windows refuses to
//! replace or delete a program that is running — the self-update that runs this install runs from
//! it — but lets it be renamed (both measured 2026-11-26): the old program is set aside as
//! `council-hooks.old.exe` first, and the next install removes it once it has exited.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

const NO_START_HINTS: [&str; 2] = [
    "The Linux glibc builds need glibc 2.17 or newer, the musl builds need nothing; NixOS runs the",
    "glibc ones only with nix-ld. Exit 126 is also a directory mounted noexec: set TMPDIR to one that is not.",
];

/// The program's own place under the hooks root.
pub fn place_of(root: &Path) -> PathBuf {
    root.join("ai-council-bin")
        .join(format!("council-hooks{}", std::env::consts::EXE_SUFFIX))
}

/// False — and said — when the program could not be put in place.
pub fn program(root: &Path, platform: &str) -> bool {
    let build = if platform.is_empty() {
        "this build".to_owned()
    } else {
        format!("the {platform} build")
    };
    let target = place_of(root);
    let dir = target.parent().unwrap_or(root).to_path_buf();
    if cfg!(windows) {
        remove_set_aside(&dir);
    }
    match staged_answer(&dir, &build) {
        Ok((staged, answer)) => match replace(&staged, &target, cfg!(windows)) {
            Ok(()) => {
                println!("[ok] Hook program: {answer}");
                true
            }
            Err(_) => {
                let _ = fs::remove_file(&staged);
                unavailable(
                    &format!("{build} could not be put in {}", dir.display()),
                    false,
                )
            }
        },
        Err((why, no_start)) => unavailable(&why, no_start),
    }
}

/// `staged` renamed over `target`; with `aside`, a `target` already there is first renamed out of
/// the way under a name no other old copy holds.
fn replace(staged: &Path, target: &Path, aside: bool) -> std::io::Result<()> {
    if aside && target.exists() {
        let set_aside = (0..)
            .map(|n| target.with_file_name(set_aside_name(n)))
            .find(|name| !name.exists() || fs::remove_file(name).is_ok())
            .unwrap_or_default();
        fs::rename(target, set_aside)?;
    }
    fs::rename(staged, target)
}

/// `council-hooks.old.exe`, then `council-hooks.old.1.exe`, …: one an old copy that still runs keeps.
fn set_aside_name(n: u32) -> String {
    let suffix = std::env::consts::EXE_SUFFIX;
    match n {
        0 => format!("council-hooks.old{suffix}"),
        n => format!("council-hooks.old.{n}{suffix}"),
    }
}

/// Every program an earlier install set aside, removed where it no longer runs.
fn remove_set_aside(dir: &Path) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        if entry
            .file_name()
            .to_string_lossy()
            .starts_with("council-hooks.old")
        {
            let _ = fs::remove_file(entry.path());
        }
    }
}

/// The copy under its temporary name and its `version` answer; or why not, and whether it is the
/// build that did not start at all.
fn staged_answer(dir: &Path, build: &str) -> Result<(PathBuf, String), (String, bool)> {
    let stage = || -> std::io::Result<PathBuf> {
        let staged = dir.join(format!(
            ".council-hooks.new.{}{}",
            std::process::id(),
            std::env::consts::EXE_SUFFIX
        ));
        fs::create_dir_all(dir)?;
        fs::copy(std::env::current_exe()?, &staged)?;
        executable(&staged)?;
        Ok(staged)
    };
    let staged = stage().map_err(|_| {
        (
            format!("{build} could not be put in {}", dir.display()),
            false,
        )
    })?;
    match answer(&staged, build) {
        Ok(said) => Ok((staged, said)),
        Err((why, no_start)) => {
            let _ = fs::remove_file(&staged);
            Err((format!("{why} in {}", dir.display()), no_start))
        }
    }
}

fn answer(program: &Path, build: &str) -> Result<String, (String, bool)> {
    let output = Command::new(program)
        .arg("version")
        .stdin(Stdio::null())
        .output()
        .map_err(|error| (format!("{build} does not start here: {error}"), true))?;
    let said = format!(
        "{}{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    )
    .trim_end()
    .to_owned();
    match output.status.code() {
        Some(0) => Ok(said),
        Some(code @ (126 | 127)) => Err((
            format!("{build} does not start here (exit {code}): {said}"),
            true,
        )),
        code => Err((
            format!(
                "{build} failed to answer 'version' (exit {}): {said}",
                code.unwrap_or(-1)
            ),
            false,
        )),
    }
}

#[cfg(unix)]
fn executable(path: &Path) -> std::io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(path, fs::Permissions::from_mode(0o755))
}

#[cfg(not(unix))]
fn executable(_path: &Path) -> std::io::Result<()> {
    Ok(())
}

fn unavailable(why: &str, no_start: bool) -> bool {
    eprintln!("ERROR: the AI Council hook program cannot run on this machine: {why}");
    if no_start {
        for line in NO_START_HINTS {
            eprintln!("       {line}");
        }
    }
    eprintln!(
        "       Nothing was installed or changed: every Council hook runs on this program (HK-D8)."
    );
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    /// What Windows does, on any system: the program in place is set aside, not overwritten, the new
    /// one takes its name, and the next install removes the old copy.
    #[test]
    fn a_program_in_place_is_set_aside_and_removed_by_the_next_install() {
        let dir = std::env::temp_dir().join(format!("place-aside-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let target = dir.join(format!("council-hooks{}", std::env::consts::EXE_SUFFIX));
        let staged = dir.join("staged");
        fs::write(&target, "old").unwrap();
        fs::write(&staged, "new").unwrap();
        replace(&staged, &target, true).unwrap();
        let aside = dir.join(set_aside_name(0));
        assert_eq!(fs::read_to_string(&target).unwrap(), "new");
        assert_eq!(fs::read_to_string(&aside).unwrap(), "old");
        remove_set_aside(&dir);
        assert!(!aside.exists() && target.exists());
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn without_setting_aside_the_new_program_simply_takes_the_place() {
        let dir = std::env::temp_dir().join(format!("place-plain-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let target = dir.join("council-hooks");
        fs::write(&target, "old").unwrap();
        fs::write(dir.join("staged"), "new").unwrap();
        replace(&dir.join("staged"), &target, false).unwrap();
        assert_eq!(fs::read_to_string(&target).unwrap(), "new");
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
        fs::remove_dir_all(&dir).unwrap();
    }
}
