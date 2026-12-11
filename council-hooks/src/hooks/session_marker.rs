//! `session-marker` (session start, injected-shaped): publishes the client's CURRENT session id
//! where Council's stdio MCP bridge reads it (AF-347), as `session-marker.sh` did —
//! `<marker dir>/<client pid>`, the id on the first line and the client's start signature on the
//! second (`crate::process::start_signature`, the bridge's own derivation).
//!
//! The bridge is a child of the client — or of a helper process of the client's that runs its program,
//! which the bridge reads past (`process::kin`) — and knows only its ancestors' pids, so the marker is
//! keyed by the client's pid. The client is the NEAREST ancestor whose name, or whose executable's name, is
//! one of the agent's client names (`ClientProcess::runs_as`) — or, for a client that runs its hooks in
//! a helper of its own program (Amp's plugin runtime), the farthest process of that program above it;
//! the pid the client declares in its
//! environment, where it declares one, is taken only when no ancestor has that name and the pid is
//! among the ancestors — in a nested launch that variable is the OUTER client's, and taking it would
//! stamp this session onto another client's calls. The id is the client's session variable (it
//! follows `/clear`) where the client hands one to its hooks, else the payload's.
//!
//! The marker is written through a rename, so a bridge reading it sees the old line or the new one.
//! Markers of clients that are gone — a dead pid, or a live pid whose signature of the same source
//! differs (a recycled pid) — are collected, at most 200 files a run; a signature of another source
//! is no evidence, and that marker stays.
//!
//! It prints nothing and always exits 0: a marker that cannot be written must never be the reason a
//! session fails to start; without one the bridge reports its calls unattributed, which is honest.
//!
//! What it does not do: run for an agent whose dialect names no client process (nothing says whose
//! child the bridge is, so no marker is written and the bridge's calls go unattributed — the agent's
//! lacks say so), or on Windows (HK-4.1).

use std::fs;
use std::path::Path;

use crate::event::Inbound;
use crate::hook::{read_stdin, Hook};
use crate::log::HookLog;
use crate::places::{self, SESSION_MARKER_DIR};
use crate::process::{self, ClientProcess};

const NAME: &str = "session-marker";
const ANCESTORS: usize = 5;
const PRUNE_AT_MOST: usize = 200;

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    let session = match hook.read(&payload) {
        Inbound::StepAside(caller) => {
            log.step(&hook.step_aside_line(&caller));
            log.end(0);
            return 0;
        }
        Inbound::Event(event) => event.session_id,
        Inbound::Empty => String::new(),
    };
    match hook.client() {
        Some(client) => publish(hook, &log, &client, session),
        None => log.step("this agent's dialect names no client process; no marker to write"),
    }
    log.end(0);
    0
}

fn publish(hook: &Hook, log: &HookLog, client: &ClientProcess, payload_session: String) {
    let session = client
        .session_var
        .and_then(|var| hook.env.get(var))
        .map(str::to_owned)
        .unwrap_or(payload_session);
    let pid = client_pid(client, client.pid_var.and_then(|var| hook.env.get(var)))
        .map(|pid| publisher(client, pid));
    let (Some(pid), false) = (pid, session.is_empty()) else {
        let pid = pid.map(|p| p.to_string()).unwrap_or_default();
        return log.step(&format!(
            "no marker written (session='{session}' client_pid='{pid}')"
        ));
    };
    let dir = places::resolved(hook.env, SESSION_MARKER_DIR);
    make_private_dir(&dir);
    let marker = dir.join(pid.to_string());
    let signature = process::start_signature(pid).unwrap_or_default();
    let partial = dir.join(format!("{pid}.{}", std::process::id()));
    let written = fs::write(&partial, format!("{session}\n{signature}\n"))
        .and_then(|()| fs::rename(&partial, &marker));
    match written {
        Ok(()) => log.step(&format!("marker {} -> {session}", marker.display())),
        Err(_) => {
            let _ = fs::remove_file(&partial);
            log.step(&format!("could not write {}", marker.display()));
        }
    }
    prune(&dir, pid);
}

/// The nearest ancestor named as the client, else the declared pid if it is an ancestor.
fn client_pid(client: &ClientProcess, declared: Option<&str>) -> Option<u32> {
    let declared: Option<u32> = declared.and_then(|d| d.parse().ok());
    let mut declared_seen = None;
    let mut pid = process::own_parent();
    for _ in 0..ANCESTORS {
        let Some(current) = pid.filter(|p| *p > 1) else {
            break;
        };
        if declared == Some(current) {
            declared_seen = Some(current);
        }
        let name = process::name_of(current).unwrap_or_default();
        if client.runs_as(current, &name) {
            return Some(current);
        }
        pid = process::parent_of(current);
    }
    declared_seen
}

/// The process the session is published under: the client itself, or — where the client runs its hooks
/// in a helper of its own program (`ClientProcess::helper_runs_hooks`) — the farthest of the processes of
/// that program in a row, the one that starts the bridge.
fn publisher(client: &ClientProcess, pid: u32) -> u32 {
    if !client.helper_runs_hooks {
        return pid;
    }
    process::kin(pid).last().copied().unwrap_or(pid)
}

fn prune(dir: &Path, own: u32) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let files = entries.flatten().map(|e| e.path()).filter(|p| p.is_file());
    for file in files.take(PRUNE_AT_MOST) {
        let name = file
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        if let Some(owner) = abandoned_write_owner(&name) {
            if !process::alive(owner) {
                let _ = fs::remove_file(&file);
            }
            continue;
        }
        let Ok(pid) = name.parse::<u32>() else {
            continue; // not a marker: someone else's file
        };
        if pid != own && is_stale(&file, pid) {
            let _ = fs::remove_file(&file);
        }
    }
}

/// `<pid>.<pid>`: a write the hook was killed in the middle of; the owning client is the first pid.
fn abandoned_write_owner(name: &str) -> Option<u32> {
    let (owner, writer) = name.split_once('.')?;
    let starts_with_digit = writer.as_bytes().first().is_some_and(u8::is_ascii_digit);
    if !starts_with_digit || owner.is_empty() || !owner.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    owner.parse().ok()
}

fn is_stale(marker: &Path, pid: u32) -> bool {
    if !process::alive(pid) {
        return true;
    }
    let recorded = fs::read_to_string(marker).unwrap_or_default();
    let recorded = recorded.lines().nth(1).unwrap_or("");
    let current = process::start_signature(pid).unwrap_or_default();
    let same_source = ["boot:", "wall:"]
        .iter()
        .any(|kind| recorded.starts_with(kind) && current.starts_with(kind));
    same_source && recorded != current
}

#[cfg(unix)]
fn make_private_dir(dir: &Path) {
    use std::os::unix::fs::PermissionsExt;
    let _ = fs::create_dir_all(dir);
    let _ = fs::set_permissions(dir, fs::Permissions::from_mode(0o700));
}

#[cfg(not(unix))]
fn make_private_dir(dir: &Path) {
    let _ = fs::create_dir_all(dir);
}
