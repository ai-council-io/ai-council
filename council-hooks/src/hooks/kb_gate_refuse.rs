//! The KB gate's per-window refusal budget and the reply it emits while that budget lasts.
//! A missing receipt has its own bounded fallback for clients that cannot report refusals.
//! Neither counter measures MCP availability.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use super::kb_gate::{current_window, Call, PHRASE};
use super::kb_gate_open::Delivery;
use super::kb_gate_place::{marker, or_window, Place};
use super::kb_gate_text::{self, Said};
use crate::mcp_registration;
use crate::project::Project;
use crate::refusal::{self, Verdict};

pub(super) fn refuse(call: &Call, project: &Project, place: &Place, delivery: &Delivery) {
    let window = current_window(call, place);
    let state = window.as_deref().map(|w| state_dir(w, &project.id));
    if state.as_deref().is_some_and(|dir| spent(call, place, dir)) {
        return;
    }
    let Some(endpoint) = registered(call) else {
        return;
    };
    if let Some(dir) = &state {
        owe(call, dir);
    }
    let pending_left = leave_pending(call, project, place, window.as_deref());
    let session = !call.event.session_id.is_empty();
    let window_marked = session && window.is_some_and(|w| marker(&w, &project.id, "").is_file());
    log_deny(call, place);
    let api = api(call);
    let said = Said {
        place,
        delivery,
        window_marked,
        pending_left,
        endpoint: &endpoint,
        api: &api,
        help: &call.gate.help,
    };
    print_refusal(call, &said);
}

/// Step 9: the sentence naming Council's MCP registration; `None` (let through) without one.
fn registered(call: &Call) -> Option<String> {
    let cwd = std::env::current_dir().unwrap_or_default();
    let said = (call.gate.registration)(call.hook.env, &call.project_dir, &cwd);
    if said.is_none() {
        call.log
            .step("ai-council MCP server not registered — fail-open");
    }
    said
}

/// The address the hooks reach Council at, as the refusal may print it.
fn api(call: &Call) -> String {
    mcp_registration::address(call.hook.env.get("AI_COUNCIL_URL").unwrap_or(""))
}

fn print_refusal(call: &Call, said: &Said) {
    let program = std::env::current_exe()
        .map(|p| p.display().to_string())
        .unwrap_or_default();
    let reason = kb_gate_text::reason(&call.tool.name, said, call.gate.prefix, &program);
    super::kb_gate::refuse_with(call, reason);
}

fn state_dir(window: &Path, project: &str) -> PathBuf {
    window.join(format!("kb-denials-{project}"))
}

/// Retire the entire run, including receipts that have yet to settle.
pub(super) fn reset(window: &Path, project: &str) {
    let dir = state_dir(window, project);
    let retired = dir.with_extension(unique_name());
    if fs::rename(&dir, &retired).is_ok() {
        let _ = fs::remove_dir_all(retired);
    }
}

fn unique_name() -> String {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    format!("{}-{}", std::process::id(), now.as_nanos())
}

fn spent(call: &Call, place: &Place, dir: &Path) -> bool {
    settle(call, place, dir);
    let Ok(max) = call
        .config
        .value("kb_gate_max_denials", "3")
        .trim()
        .parse::<usize>()
    else {
        return false;
    };
    for kind in ["confirmed", "unconfirmed"] {
        let count = refusals(&dir.join(kind)).count();
        if count >= max {
            call.log.step(&format!(
                "GIVING UP after {count} {kind} refusals in this window — failing open"
            ));
            return true;
        }
    }
    false
}

fn refusals(dir: &Path) -> impl Iterator<Item = fs::DirEntry> {
    fs::read_dir(dir).into_iter().flatten().flatten()
}

/// Each receipt is moved at most once, even if parallel hooks see the same verdict.
fn settle(call: &Call, place: &Place, dir: &Path) {
    let unknown_max: Option<u32> = call
        .hook
        .env
        .get("AI_COUNCIL_OWED_UNKNOWN_MAX")
        .map_or(Some(2), |v| v.trim().parse().ok());
    for entry in refusals(&dir.join("owed")) {
        let owed = entry.path();
        let kind = match refusal::verdict(&owed, &place.transcript, Some(call.form)) {
            (Verdict::Arrived, _) => "confirmed",
            (Verdict::Unknown, count) if unknown_max.is_some_and(|max| count >= max) => {
                "unconfirmed"
            }
            (Verdict::Lost, _) => {
                let _ = fs::remove_dir_all(&owed);
                continue;
            }
            (Verdict::Unknown, _) => continue,
        };
        let bucket = dir.join(kind);
        let _ = fs::create_dir(&bucket);
        if fs::rename(&owed, bucket.join(entry.file_name())).is_ok() {
            call.log.step(&format!(
                "KB gate refusal {}: {kind}",
                entry.file_name().to_string_lossy()
            ));
        }
    }
}

fn owe(call: &Call, dir: &Path) {
    let id = &call.event.reader.call_id;
    if crate::window::is_plain_name(id)
        && ["confirmed", "unconfirmed"]
            .iter()
            .any(|kind| dir.join(kind).join(id).exists())
    {
        return;
    }
    if refusal::owe_in(&dir.join("owed"), id, PHRASE).is_none() {
        let _ = fs::create_dir_all(dir.join("unconfirmed").join(unique_name()));
        call.log
            .step("KB gate refusal could not be recorded for a receipt");
    }
}

/// The territory left behind, so the knowledge call that answers this refusal opens it.
fn leave_pending(call: &Call, project: &Project, place: &Place, window: Option<&Path>) -> bool {
    if call.event.session_id.is_empty() || place.territory.is_empty() {
        return false;
    }
    let Some(dir) = window else {
        return false;
    };
    fs::write(
        dir.join(format!("kb-pending-{}", project.id)),
        &place.territory,
    )
    .is_ok()
}

fn log_deny(call: &Call, place: &Place) {
    let id = &call.event.reader.call_id;
    let id = if id.is_empty() { "unnamed" } else { id };
    let read = u8::from(place.transcript_read);
    call.log.step(&format!(
        "DENY {} (call {id}) — KB not consulted about {} (asked {} in window, {} before it, transcript read={read})",
        call.tool.name,
        or_window(&place.territory),
        place.asked_in_window,
        place.asked_before
    ));
}
