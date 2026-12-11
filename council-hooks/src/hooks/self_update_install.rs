//! What `self-update` runs once Council advertises a newer version (HK-D16): the hooks archive
//! downloaded into the hooks root, the build it carries for this install's platform (`program` in
//! the state file) taken out beside the program, and that build's own `install --archive … --from …`
//! run — so the new version puts itself in place, as the loaders have it do. No bash, no
//! `/install-hooks.sh`: the same road on Linux, macOS and Windows.
//!
//! The build runs from `<hooks root>/ai-council-bin`, not from the temporary directory: a /tmp
//! mounted noexec would stop it there, and `install` checks the program answers in that directory
//! anyway. Its output and errors go into `self-update.log` as one stream, in the order it wrote them.
//!
//! What it does not do: choose another platform when the archive no longer carries this install's —
//! that is said (`update-failed no-build …`) and nothing runs; check the archive against the
//! advertised digest — the state the install records afterwards is compared (`digest-mismatch`).

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

use crate::budget::Budget;
use crate::config::Config;
use crate::http::Http;
use crate::install::archive;

/// The archive is several megabytes; on a slow link it is the longest step of the update.
const ARCHIVE_FOR: Duration = Duration::from_secs(120);

/// The downloaded archive and the build taken out of it; both are removed when this is dropped.
pub struct Staged {
    pub archive: PathBuf,
    pub build: PathBuf,
}

impl Drop for Staged {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.archive);
        let _ = fs::remove_file(&self.build);
    }
}

/// Why nothing was staged: the archive did not arrive, or the build could not be taken out of it.
pub enum NotStaged {
    Unreachable,
    Failed(String),
}

/// The archive from `base`, and this platform's build out of it, both under `root`.
pub fn stage(
    config: &Config,
    root: &Path,
    base: &str,
    platform: &str,
) -> Result<Staged, NotStaged> {
    let pid = std::process::id();
    let bin = root.join("ai-council-bin");
    let staged = Staged {
        archive: root.join(format!(
            "{}{pid}.tar.gz",
            super::self_update::FETCHED_ARCHIVE
        )),
        build: bin.join(format!(
            ".council-hooks.update.{pid}{}",
            std::env::consts::EXE_SUFFIX
        )),
    };
    let url = format!("{base}/agent/ai-council-hooks.tar.gz");
    let answer = Http::new(config).patient().anonymous().download_within(
        &url,
        &Budget::unbounded(),
        ARCHIVE_FOR,
        &staged.archive,
    );
    if !matches!(answer, Ok(status) if (200..300).contains(&status)) {
        return Err(NotStaged::Unreachable);
    }
    take_build(&staged, &bin, platform)?;
    Ok(staged)
}

fn take_build(staged: &Staged, bin: &Path, platform: &str) -> Result<(), NotStaged> {
    archive::check(&staged.archive).map_err(|_| NotStaged::Failed("archive-unreadable".into()))?;
    let _ = fs::create_dir_all(bin);
    match archive::extract_build(&staged.archive, platform, &staged.build) {
        Ok(true) => executable(&staged.build)
            .map_err(|_| NotStaged::Failed(format!("not-runnable platform={platform}"))),
        Ok(false) => Err(NotStaged::Failed(format!("no-build platform={platform}"))),
        Err(_) => Err(NotStaged::Failed("archive-unreadable".into())),
    }
}

/// Where the install runs, and what it is handed in its environment — never on its arguments,
/// which every user of the machine can read.
pub struct Handed<'a> {
    pub root: &'a Path,
    pub base: &'a str,
    pub key: &'a str,
    pub mcp_override: &'a str,
    pub platform: &'a str,
    pub log: &'a Path,
}

/// The staged build's `install`, its exit code (127 when it did not start).
pub fn install(staged: &Staged, handed: &Handed) -> i32 {
    let archive = staged.archive.display().to_string();
    let mut command = Command::new(&staged.build);
    command
        .args(["install", "--archive", &archive, "--from", handed.base])
        .args(["--program", handed.platform])
        .env("AI_COUNCIL_URL", handed.base)
        .env("AI_COUNCIL_API_TOKEN", handed.key)
        .env("AI_COUNCIL_HOOKS_ROOT", handed.root)
        .stdin(Stdio::null());
    if handed.mcp_override.is_empty() {
        command.env_remove("AI_COUNCIL_MCP_URL");
    } else {
        command.env("AI_COUNCIL_MCP_URL", handed.mcp_override);
    }
    let (out, err) = log_streams(handed.log);
    match command.stdout(out).stderr(err).status() {
        Ok(status) => status.code().unwrap_or(1),
        Err(_) => 127,
    }
}

/// The log, opened once for both streams; nowhere when it cannot be opened — the install still runs.
fn log_streams(log: &Path) -> (Stdio, Stdio) {
    let opened = crate::log::open_own(log);
    match opened.and_then(|file| Ok((file.try_clone()?, file))) {
        Ok((out, err)) => (Stdio::from(out), Stdio::from(err)),
        Err(_) => (Stdio::null(), Stdio::null()),
    }
}

#[cfg(unix)]
fn executable(path: &Path) -> std::io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(path, fs::Permissions::from_mode(0o755))
}

#[cfg(not(unix))]
fn executable(path: &Path) -> std::io::Result<()> {
    fs::File::open(path).map(drop)
}
