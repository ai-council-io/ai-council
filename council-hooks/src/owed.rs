//! What the delivery hook does with its unsettled hand-overs before anything new: step 0 of
//! `deliver-to-agent.sh` — the loop over `hook_owed_refusals … delivery` with `_hook_commit_owed` and
//! `_hook_return_owed` — in the debt's own layout, so a hand-over the bash hook opened is settled by
//! the program and the other way round.
//!
//! A debt (`refusal::Debtor::owe`) holds what one refusal handed over: `items/` (the queue files),
//! `ledgers/` (their `.reg-`, `.kno-` and `.rcp-` files), `window` (the window it was printed in),
//! `reports` (the render reports' names), and, when the rulebook went with it, `rulebook` (the marker)
//! and `rulebook.versions`. On `Arrived` the books are written; on `Lost`, or `Unknown` past the
//! bound, the material goes back to the queue; under the bound nothing new is sent.
//!
//! What it does not do:
//! - write a window's books into another window: a hand-over that arrived in a window the reader has
//!   since compacted settles its queue items and reports, not its ledgers or marker;
//! - tell apart which `Unknown` will become `Arrived`: past the bound it re-delivers — a repeat, never
//!   a loss;
//! - say anything to the operator itself: it names the notice, and the hook prints it.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::refusal::{self, Debtor, Verdict};
use crate::{ledger, rulebook};

/// `OWED_UNKNOWN_MAX`'s default: verdict-less calls to wait before handing the material over again.
pub const UNKNOWN_MAX: u32 = 2;
// Sibling PreToolUse hooks may still be running before the client records a refusal. A batch
// can consume the whole count in milliseconds, so give the client a full context-hook timeout.
const RECEIPT_GRACE: Duration = Duration::from_secs(35);

/// The hook's places for this reader.
#[derive(Debug, Clone, Copy)]
pub struct Places<'a> {
    pub session_dir: &'a Path,
    /// `pending-delivery` of the reader.
    pub queue: &'a Path,
    /// The reader's current window.
    pub window: &'a Path,
    /// The reader's own transcript, the witness.
    pub transcript: &'a str,
    /// How the reader's agent writes it.
    pub form: Option<&'static crate::transcript::Form>,
}

/// What settling every debt came to.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Settled {
    /// A debt is still waiting for its verdict: nothing new goes out on this call.
    pub pending: bool,
    /// Said to the operator: a delivery turned out not to have arrived.
    pub lost_notice: Option<&'static str>,
    /// What happened, for the hook's log.
    pub log: Vec<String>,
}

const LOST: &str = "AI Council: the previous delivery did not reach the agent — another PreToolUse hook refused the same tool call and the client carried only its text. Sending it again.";
const UNCONFIRMED: &str =
    "AI Council: the previous delivery was never confirmed in the transcript. Sending it again.";

/// The loop of step 0: every debt of `debtor`, by its verdict.
pub fn settle_all(debtor: &Debtor, places: &Places, unknown_max: u32, now: i64) -> Settled {
    let mut settled = Settled::default();
    for owed in debtor.owed() {
        let (verdict, unknowns) = refusal::verdict(&owed, places.transcript, places.form);
        match verdict {
            Verdict::Arrived => {
                let how = "confirmed by the transcript — the model has it";
                settled.log.extend(commit(&owed, places, how, now, true));
            }
            Verdict::Lost => {
                let why = "LOST to another hook's refusal on the same call";
                settled.log.extend(give_back(&owed, places.queue, why));
                settled.lost_notice = Some(LOST);
            }
            Verdict::Unknown if unknowns >= unknown_max && receipt_grace_elapsed(&owed) => {
                let why = format!("UNCONFIRMED after {unknowns} calls");
                settled.log.extend(give_back(&owed, places.queue, &why));
                settled.lost_notice = Some(UNCONFIRMED);
            }
            Verdict::Unknown => {
                settled.pending = true;
                let name = name_of(&owed);
                settled.log.push(format!(
                    "hand-over {name} has no verdict yet ({unknowns}/{unknown_max}) — holding"
                ));
            }
        }
    }
    settled
}

fn receipt_grace_elapsed(owed: &Path) -> bool {
    !crate::reanalysis::touched_within(&owed.join("phrase"), RECEIPT_GRACE)
}

fn name_of(path: &Path) -> String {
    path.file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default()
}

/// The files directly in `dir`, dot-names included.
fn files_in(dir: &Path) -> Vec<PathBuf> {
    let mut found: Vec<PathBuf> = fs::read_dir(dir)
        .map(|entries| {
            entries
                .flatten()
                .map(|e| e.path())
                .filter(|p| p.is_file())
                .collect()
        })
        .unwrap_or_default();
    found.sort();
    found
}

/// `_hook_return_owed`: the hand-over's contents back into the queue; the reports stay parked and no
/// marker is written, so all of it comes again on its own.
pub fn give_back(owed: &Path, queue: &Path, why: &str) -> Vec<String> {
    let mut log = Vec::new();
    let _ = fs::create_dir_all(queue);
    let ledgers = files_in(&owed.join("ledgers"));
    for item in ledgers.into_iter().chain(files_in(&owed.join("items"))) {
        let name = name_of(&item);
        if fs::rename(&item, queue.join(&name)).is_err() {
            log.push(format!(
                "owed item {name} could not be put back into the queue"
            ));
        }
    }
    log.push(format!(
        "HAND-OVER {why}: {} — material returned to the queue",
        name_of(owed)
    ));
    let _ = fs::remove_dir_all(owed);
    log
}

/// `_hook_commit_owed`: the books of a hand-over that reached the reader. `how` says how that is
/// known — the transcript, or nothing at all for a call without a `tool_use_id`.
pub fn commit(owed: &Path, places: &Places, how: &str, now: i64, confirmed: bool) -> Vec<String> {
    let mut log = Vec::new();
    let printed_in = fs::read_to_string(owed.join("window")).unwrap_or_default();
    let printed_in = printed_in.split('\n').next().unwrap_or("");
    if !printed_in.is_empty() && Path::new(printed_in) == places.window {
        commit_ledgers(&owed.join("ledgers"), places.window, now, confirmed);
        log.extend(commit_rulebook(owed));
    } else if !printed_in.is_empty() {
        log.push(format!(
            "hand-over {} arrived in a window the reader has since compacted — ledgers and marker not written",
            name_of(owed)
        ));
    }
    promote_reports(owed, places.session_dir);
    log.push(format!("HAND-OVER settled: {} — {how}", name_of(owed)));
    let _ = fs::remove_dir_all(owed);
    log
}

fn commit_place(window: &Path, item: &str, marker: &str) {
    let Some(key) = item
        .strip_prefix("context-")
        .filter(|k| crate::window::is_plain_name(k))
    else {
        return;
    };
    if marker.starts_with("kb-ok-") && Path::new(marker).file_name() == Some(marker.as_ref()) {
        let _ = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(window.join(marker));
        crate::seen::mark(window, key);
    }
}

fn commit_ledgers(ledgers: &Path, window: &Path, now: i64, confirmed: bool) {
    for file in files_in(ledgers) {
        let name = name_of(&file);
        let Ok(text) = fs::read_to_string(&file) else {
            continue;
        };
        if name.starts_with(".reg-") {
            ledger::commit_conventions(&text, window, now);
        } else if name.starts_with(".kno-") {
            ledger::commit_knowledge(&text, window, now);
        } else if let Some(item) = name
            .strip_prefix(ledger::PLACE_PREFIX)
            .filter(|_| confirmed)
        {
            commit_place(window, item, &text);
        }
    }
}

/// The marker and its versions, for a hand-over that carried the rulebook; for a rulebook too wide
/// for one call, the pages state moves on instead and the marker waits for the last page.
fn commit_rulebook(owed: &Path) -> Option<String> {
    let named = fs::read_to_string(owed.join("rulebook")).ok()?;
    let marker = named.split('\n').next().unwrap_or("");
    if marker.is_empty() {
        return Some(not_written("unnamed"));
    }
    if let Ok(state) = fs::read_to_string(owed.join("rulebook.pages")) {
        return advance(marker, &state);
    }
    let written = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(marker)
        .is_ok()
        && Path::new(marker).is_file();
    if written {
        let versions = PathBuf::from(format!("{marker}.versions"));
        rulebook::commit_versions(
            &owed.join("rulebook.versions"),
            &versions,
            rulebook::Mode::Replace,
        );
        // The pages are the rulebook now: the state that led here is spent.
        let _ = fs::remove_file(format!("{marker}.pages"));
        let _ = fs::remove_file(format!("{marker}.pages.versions"));
        return None;
    }
    Some(not_written(marker))
}

fn not_written(shown: &str) -> String {
    format!(
        "MARKER NOT WRITTEN: {shown} — the transcript stands in for it; where the client does not \
         record the denial, the rulebook re-delivers on every tool call"
    )
}

/// A page of a rulebook too wide for one call: the pages state moves to the next one, written beside
/// the marker and renamed in. The marker is still missing, and only the last page writes it.
fn advance(marker: &str, state: &str) -> Option<String> {
    let pages = PathBuf::from(format!("{marker}.pages"));
    let partial = PathBuf::from(format!("{}.tmp.{}", pages.display(), std::process::id()));
    if fs::write(&partial, state).is_ok() && fs::rename(&partial, &pages).is_ok() {
        return None;
    }
    let _ = fs::remove_file(&partial);
    Some(format!("PAGE NOT RECORDED: {marker} — the page came again"))
}

/// The render reports, promoted from `render-parked` to `render-outbox`: the moment a reader
/// provably has the text.
fn promote_reports(owed: &Path, session_dir: &Path) {
    let names = fs::read_to_string(owed.join("reports")).unwrap_or_default();
    for name in names.lines().filter(|n| !n.is_empty()) {
        let parked = session_dir
            .join("render-parked")
            .join(format!("{name}.json"));
        if !parked.is_file() {
            continue;
        }
        let outbox = session_dir.join("render-outbox");
        let _ = fs::create_dir_all(&outbox);
        let _ = fs::rename(&parked, outbox.join(format!("{name}.json")));
    }
}
