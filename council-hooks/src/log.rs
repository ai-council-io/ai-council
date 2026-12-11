//! The hook log: the file, the line shape and the rotation of `hook_log.sh`, so every reader of
//! that log reads the program's lines too.
//!
//! The invariant `hook_log.sh` owes its callers holds here: logging can fail, and failing never
//! changes what the hook decides. Every write is best effort and reports nothing.
//!
//! The log and the side logs beside it lie in the machine's shared `/tmp` and carry what the person
//! typed and read, so each is opened as the person's own file (`open_own`): created `0600`, closed
//! to others when an older program left it open, never followed through a link and never written
//! when another user owns it.
//!
//! What it does not do: when the local time zone cannot be read, a line carries UTC time with no
//! mark saying so. A second user of the machine gets no log at the default place while the first
//! user's file stands there — their lines are dropped, as any line that cannot be written is.

use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::Instant;

use time::macros::format_description;
use time::OffsetDateTime;

use crate::env::Env;
use crate::places::Places;

const SWITCH: &str = "AI_COUNCIL_HOOK_LOG";
const MAX_BYTES: &str = "AI_COUNCIL_HOOK_LOG_MAX_BYTES";
const DEFAULT_MAX_BYTES: u64 = 33_554_432;

pub struct HookLog {
    name: String,
    file: Option<PathBuf>,
    started: Instant,
}

impl HookLog {
    /// `hook_log_init NAME`: make the log's directory, roll a large log aside, write START.
    pub fn start(name: &str, env: &Env) -> Self {
        let file = (env.get(SWITCH) != Some("0")).then(|| Places::resolve(env).log_file);
        if let Some(path) = &file {
            prepare(path, max_bytes(env));
        }
        let log = Self {
            name: name.to_owned(),
            file,
            started: Instant::now(),
        };
        log.line("START");
        log
    }

    pub fn input(&self, data: &str) {
        self.line(&labelled("INPUT", data));
    }

    pub fn step(&self, message: &str) {
        self.line(&format!("STEP: {message}"));
    }

    /// What the hook answered, and the line it showed the person, if any.
    pub fn output(&self, data: &str, said: Option<&str>) {
        self.line(&labelled("OUTPUT", data));
        if let (false, Some(said)) = (data.is_empty(), said.filter(|said| !said.is_empty())) {
            self.line(&format!("SAID TO THE PERSON: {said}"));
        }
    }

    pub fn end(&self, code: i32) {
        let millis = self.started.elapsed().as_millis();
        self.line(&format!("END exit={code} duration={millis}ms"));
    }

    fn line(&self, message: &str) {
        let Some(path) = &self.file else { return };
        let text = format!(
            "[{}] [{}:{}] {message}\n",
            timestamp(),
            self.name,
            std::process::id()
        );
        if let Ok(mut handle) = open_own(path) {
            let _ = handle.write_all(text.as_bytes());
        }
    }
}

fn labelled(label: &str, data: &str) -> String {
    if data.is_empty() {
        format!("{label}: (empty)")
    } else {
        format!("{label}: {data}")
    }
}

/// `None` when the setting is not a number: bash's `[ size -gt X ]` then fails and nothing rolls.
fn max_bytes(env: &Env) -> Option<u64> {
    match env.get(MAX_BYTES) {
        None => Some(DEFAULT_MAX_BYTES),
        Some(value) => value.parse().ok(),
    }
}

/// The directory first, or every line is lost in silence; then one generation rolled aside by a
/// rename, so a writer holding the old file keeps appending to the rotated inode.
fn prepare(path: &Path, max: Option<u64>) {
    if let Some(dir) = path.parent().filter(|dir| !dir.as_os_str().is_empty()) {
        let _ = fs::create_dir_all(dir);
    }
    let size = fs::metadata(path).map(|meta| meta.len()).ok();
    let mut rotated = path.as_os_str().to_owned();
    rotated.push(".1");
    if let (Some(size), Some(max)) = (size, max) {
        if size > max {
            let _ = fs::rename(path, &rotated);
        }
    }
    close_to_others(Path::new(&rotated));
}

/// What to do with a log file, from its owner, the person's own id and its mode bits.
#[derive(Debug, PartialEq, Eq)]
enum Standing {
    /// The person's own regular file, open to nobody else.
    Own,
    /// The person's own regular file that others may read or write: close it, then write.
    OwnButOpen,
    /// Another user's file, or not a regular file (a FIFO, a device): never written.
    NotOwn,
}

const REGULAR: u32 = 0o100_000;
const FILE_TYPE: u32 = 0o170_000;

fn standing(owner: u32, me: u32, mode: u32) -> Standing {
    if owner != me || mode & FILE_TYPE != REGULAR {
        Standing::NotOwn
    } else if mode & 0o077 != 0 {
        Standing::OwnButOpen
    } else {
        Standing::Own
    }
}

/// `path` opened to append as the person's own file, created `0600` when it is not there.
#[cfg(unix)]
pub fn open_own(path: &Path) -> io::Result<File> {
    use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
    let file = OpenOptions::new()
        .create(true)
        .append(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let meta = file.metadata()?;
    match standing(meta.uid(), crate::places::user_id(), meta.mode()) {
        Standing::Own => Ok(file),
        Standing::OwnButOpen => {
            file.set_permissions(fs::Permissions::from_mode(0o600))?;
            Ok(file)
        }
        Standing::NotOwn => Err(io::Error::from(io::ErrorKind::PermissionDenied)),
    }
}

/// On Windows the log is in the person's `%TEMP%`, which takes its permissions from their profile.
#[cfg(windows)]
pub fn open_own(path: &Path) -> io::Result<File> {
    OpenOptions::new().create(true).append(true).open(path)
}

/// The logs an older program kept in `dir` — the machine's shared `/tmp`, before the log moved to the
/// hooks root (HK-D17) — closed to other users and kept: `ai-council-hooks.log`, its `.1` and the
/// side logs `ai-council-<hook>-hook.log`. Nothing writes them any more, so nothing else would close
/// them before the next reboot clears `/tmp`. Another user's file is left as it is.
pub fn close_logs_left_in(dir: &Path) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let name = name.to_string_lossy();
        let a_log = name.ends_with(".log") || name.ends_with(".log.1");
        if name.starts_with("ai-council-") && a_log {
            close_to_others(&entry.path());
        }
    }
}

/// A log nobody appends to any more (the generation rolled aside) is closed without being opened.
#[cfg(unix)]
fn close_to_others(path: &Path) {
    use std::os::unix::fs::{MetadataExt, PermissionsExt};
    let Ok(meta) = fs::symlink_metadata(path) else {
        return;
    };
    if standing(meta.uid(), crate::places::user_id(), meta.mode()) == Standing::OwnButOpen {
        let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o600));
    }
}

#[cfg(windows)]
fn close_to_others(_path: &Path) {}

/// `date '+%Y-%m-%d %H:%M:%S.%3N'`, in local time.
fn timestamp() -> String {
    let now = OffsetDateTime::now_local().unwrap_or_else(|_| OffsetDateTime::now_utc());
    let shape =
        format_description!("[year]-[month]-[day] [hour]:[minute]:[second].[subsecond digits:3]");
    now.format(&shape).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn env_for(log: &Path, extra: &[(&str, &str)]) -> Env {
        let path = log.to_str().unwrap();
        let mut pairs = vec![(crate::places::HOOK_LOG_FILE, path)];
        pairs.extend_from_slice(extra);
        Env::from_pairs(pairs)
    }

    #[test]
    fn a_log_over_its_cap_is_rolled_aside_before_the_first_line() {
        let tmp = tempfile::tempdir().unwrap();
        let file = tmp.path().join("deep/hooks.log");
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(&file, "x".repeat(20)).unwrap();
        HookLog::start("t", &env_for(&file, &[(MAX_BYTES, "10")]));
        let rotated = tmp.path().join("deep/hooks.log.1");
        assert_eq!(fs::read_to_string(rotated).unwrap(), "x".repeat(20));
        assert!(fs::read_to_string(&file).unwrap().contains("] START\n"));
    }

    #[test]
    fn a_cap_that_is_not_a_number_rolls_nothing() {
        let tmp = tempfile::tempdir().unwrap();
        let file = tmp.path().join("hooks.log");
        fs::write(&file, "x".repeat(20)).unwrap();
        HookLog::start("t", &env_for(&file, &[(MAX_BYTES, "lots")]));
        assert!(!tmp.path().join("hooks.log.1").exists());
    }

    #[test]
    fn switched_off_it_writes_nothing() {
        let tmp = tempfile::tempdir().unwrap();
        let file = tmp.path().join("hooks.log");
        let log = HookLog::start("t", &env_for(&file, &[(SWITCH, "0")]));
        log.end(0);
        assert!(!file.exists());
    }

    #[cfg(unix)]
    #[test]
    fn the_logs_older_programs_left_in_the_shared_directory_are_closed_and_kept() {
        use std::os::unix::fs::PermissionsExt;
        let tmp = tempfile::tempdir().unwrap();
        let mode = |name: &str| {
            let meta = fs::symlink_metadata(tmp.path().join(name)).unwrap();
            meta.permissions().mode() & 0o777
        };
        let ours = [
            "ai-council-hooks.log",
            "ai-council-hooks.log.1",
            "ai-council-telemetry-hook.log",
        ];
        for name in ours
            .iter()
            .chain(&["someone-else.log", "ai-council-notes.txt"])
        {
            fs::write(tmp.path().join(name), "a line\n").unwrap();
            fs::set_permissions(tmp.path().join(name), fs::Permissions::from_mode(0o664)).unwrap();
        }
        close_logs_left_in(tmp.path());
        for name in ours {
            assert_eq!(mode(name), 0o600, "{name}");
            assert_eq!(
                fs::read_to_string(tmp.path().join(name)).unwrap(),
                "a line\n"
            );
        }
        assert_eq!(mode("someone-else.log"), 0o664, "not Council's");
        assert_eq!(mode("ai-council-notes.txt"), 0o664, "not a log");
    }

    #[test]
    fn a_file_is_written_only_when_it_is_the_person_s_own_regular_file() {
        let file = REGULAR | 0o600;
        assert_eq!(standing(1000, 1000, file), Standing::Own);
        assert_eq!(standing(1000, 1000, REGULAR | 0o664), Standing::OwnButOpen);
        assert_eq!(standing(1000, 1000, REGULAR | 0o602), Standing::OwnButOpen);
        assert_eq!(
            standing(501, 1000, file),
            Standing::NotOwn,
            "another user's"
        );
        assert_eq!(standing(501, 1000, REGULAR | 0o666), Standing::NotOwn);
        let fifo = 0o010_000 | 0o600;
        assert_eq!(standing(1000, 1000, fifo), Standing::NotOwn, "a FIFO");
    }

    #[test]
    fn a_log_it_cannot_open_does_not_stop_the_hook() {
        let tmp = tempfile::tempdir().unwrap();
        let blocker = tmp.path().join("file");
        fs::write(&blocker, "").unwrap();
        let log = HookLog::start("t", &env_for(&blocker.join("hooks.log"), &[]));
        log.step("still here");
        log.end(0);
    }
}
