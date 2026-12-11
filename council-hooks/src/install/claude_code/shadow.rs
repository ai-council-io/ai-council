//! The `.mcp.json` copies that shadow the user-scope registration. A `.mcp.json` defining
//! `ai-council` OVERRIDES it for every session started in its directory or below: Claude Code looks
//! for project-scoped servers from the session's directory up to `/`, home included, while
//! `claude mcp get ai-council` keeps reporting the user-scope bridge (both measured on 2.1.280).
//! Such a session reaches Council without the bridge, and its knowledge writes are refused while
//! two of its person's checkouts report different branches. The copy is usually an old installer's.
//!
//! So each start and its parents up to `/`, then `$HOME`, are read. A non-bridge `ai-council` entry
//! is removed — with a backup beside the file, and the file itself only when nothing else is left in
//! it — when ALL of these hold (the owner's rule, 2026-09-22), and reported with its reason
//! otherwise: the file is not a link; it points at THIS Council; git does not track it, and git
//! answered; the registration it shadows is really in the user config.
//!
//! What it does not reach: a directory the install is not started under (another project's copy is
//! found when an install or a self-update runs there), and local-scope registrations kept per
//! directory inside the user config, which also outrank user scope and which no installer wrote.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

use serde_json::{Map, Value};

use crate::child;
use crate::install::files::pretty;

const GIT_WAIT: Duration = Duration::from_secs(15);

pub fn scan(starts: &[PathBuf], home: Option<&Path>, url: &str, registered: bool) {
    let url = url.trim_end_matches('/');
    let stamp = stamp();
    for dir in directories(starts, home) {
        let path = dir.join(".mcp.json");
        let Some((doc, entry)) = council_entry(&path) else {
            continue;
        };
        if let Some(reason) = why_not(&path, &entry, url, registered) {
            eprintln!(
                "[warn] {} defines 'ai-council' and OVERRIDES the user-scope session bridge for every \
                 session started in {} or below: those sessions reach Council without a session id, \
                 and knowledge writes are refused while two of your checkouts report different \
                 branches. Left alone because {reason}. Remove its 'ai-council' entry and start a new \
                 session.",
                path.display(),
                dir.display()
            );
            continue;
        }
        remove(&path, &dir, doc, url, &stamp);
    }
}

/// Every start and each of its parents up to `/`, then `$HOME`, each once.
fn directories(starts: &[PathBuf], home: Option<&Path>) -> Vec<PathBuf> {
    let mut seen: Vec<PathBuf> = Vec::new();
    let absolute = |path: &Path| std::path::absolute(path).unwrap_or_else(|_| path.to_path_buf());
    for start in starts {
        for dir in absolute(start).ancestors() {
            if !seen.iter().any(|known| known == dir) {
                seen.push(dir.to_path_buf());
            }
        }
    }
    if let Some(home) = home.map(absolute) {
        if !seen.contains(&home) {
            seen.push(home);
        }
    }
    seen
}

/// The parsed file and its `ai-council` entry, when the file defines one that is not the bridge.
fn council_entry(path: &Path) -> Option<(Map<String, Value>, Map<String, Value>)> {
    if !path.is_file() {
        return None;
    }
    let raw = fs::read_to_string(path).ok()?;
    let doc = match serde_json::from_str::<Value>(&raw) {
        Ok(Value::Object(doc)) => doc,
        Ok(_) => return None,
        Err(error) => {
            if raw.contains("ai-council") {
                eprintln!(
                    "[warn] {} mentions ai-council but is not valid JSON ({error}); left alone.",
                    path.display()
                );
            }
            return None;
        }
    };
    let entry = doc
        .get("mcpServers")?
        .get("ai-council")?
        .as_object()?
        .clone();
    (!is_bridge(&entry)).then_some((doc, entry))
}

/// Council's stdio bridge in either form: the program's `mcp-bridge`, or the Python `mcp-bridge.py`
/// it replaced, which registrations on people's disks may still name.
fn is_bridge(entry: &Map<String, Value>) -> bool {
    let Some(command) = entry.get("command") else {
        return false;
    };
    let args: Vec<&str> = entry
        .get("args")
        .and_then(Value::as_array)
        .map(|args| args.iter().filter_map(Value::as_str).collect())
        .unwrap_or_default();
    let base = |text: &str| text.rsplit(['/', '\\']).next().unwrap_or(text).to_owned();
    let program = command.as_str().map(base);
    let ours = matches!(
        program.as_deref(),
        Some("council-hooks" | "council-hooks.exe")
    );
    (ours && args == ["mcp-bridge"]) || args.iter().any(|arg| base(arg) == "mcp-bridge.py")
}

fn why_not(path: &Path, entry: &Map<String, Value>, url: &str, registered: bool) -> Option<String> {
    let theirs = entry.get("url").and_then(Value::as_str).unwrap_or("");
    let theirs = theirs.trim_end_matches('/');
    if path.is_symlink() {
        return Some(
            "it is a symlink, and editing it would change the file it points to".to_owned(),
        );
    }
    if theirs != url {
        let shown = if theirs.is_empty() { "no url" } else { theirs };
        return Some(format!("it points at {shown}, not at this Council ({url})"));
    }
    match tracked(path) {
        Some(true) => {
            return Some("git tracks it, so the change belongs in its repository".to_owned())
        }
        None => return Some("git could not say whether it tracks the file".to_owned()),
        Some(false) => {}
    }
    (!registered).then(|| {
        "the user-scope registration above did not succeed, and removing this entry would leave no \
         ai-council server at all"
            .to_owned()
    })
}

/// `Some(true)` / `Some(false)` when git answered, `None` when it could not say.
fn tracked(path: &Path) -> Option<bool> {
    let dir = path.parent()?;
    let mut command = Command::new("git");
    command
        .args(["-c", "safe.directory=*", "-C"])
        .arg(dir)
        .args(["ls-files", "--error-unmatch", "--", ".mcp.json"])
        .env_remove("GIT_DIR")
        .env_remove("GIT_WORK_TREE")
        .env("LC_ALL", "C")
        .stdin(Stdio::null());
    let done = child::capture_within(&mut command, GIT_WAIT)?;
    let said = String::from_utf8_lossy(&done.stderr);
    match done.code {
        0 => Some(true),
        1 => Some(false),
        _ if said.contains("not a git repository") => Some(false),
        _ => None,
    }
}

fn remove(path: &Path, dir: &Path, mut doc: Map<String, Value>, url: &str, stamp: &str) {
    let backup = dir.join(format!(".mcp.json.ai-council-backup-{stamp}"));
    let done = fs::copy(path, &backup)
        .map_err(|error| error.to_string())
        .and_then(|_| take_out(path, &mut doc));
    match done {
        Ok(what) => println!(
            "[fixed] {}: removed its 'ai-council' entry, a stale copy of this registration ({url}) \
             that overrode the session bridge for every session in {} or below; {what}. Backup: {}. \
             Sessions already running keep the old server until restarted.",
            path.display(),
            dir.display(),
            backup.display()
        ),
        Err(error) => eprintln!(
            "[warn] {}: could not remove its stale 'ai-council' entry ({error}); remove it by hand and \
             start a new session.",
            path.display()
        ),
    }
}

/// The entry out of the file: the file goes when nothing else was in it, and is otherwise written
/// back by a rename, with its mode.
fn take_out(path: &Path, doc: &mut Map<String, Value>) -> Result<&'static str, String> {
    let servers = doc.get_mut("mcpServers").and_then(Value::as_object_mut);
    let left = servers.map_or(0, |servers| {
        servers.remove("ai-council");
        servers.len()
    });
    if left == 0 && doc.keys().all(|key| key == "mcpServers") {
        fs::remove_file(path).map_err(|error| error.to_string())?;
        return Ok("nothing else was in it, so the file was removed");
    }
    let scratch = path.with_file_name(format!(".mcp.json.ai-council-{}", std::process::id()));
    let written = fs::write(&scratch, pretty(&Value::Object(doc.clone())))
        .and_then(|()| fs::set_permissions(&scratch, fs::metadata(path)?.permissions()))
        .and_then(|()| fs::rename(&scratch, path));
    written.map_err(|error| {
        let _ = fs::remove_file(&scratch);
        error.to_string()
    })?;
    Ok("its other servers were kept")
}

fn stamp() -> String {
    let now = time::OffsetDateTime::now_local().unwrap_or_else(|_| time::OffsetDateTime::now_utc());
    let shape = time::macros::format_description!("[year][month][day]T[hour][minute][second]");
    now.format(&shape).unwrap_or_default()
}
