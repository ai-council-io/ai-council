//! The delivery hook's drain: what another hook queued for this reader is claimed, read, handed over
//! in one refusal and recorded as owed — steps 2 and 3 of `deliver-to-agent.sh` (the claim by rename,
//! the read with its check, the debt's layout) and the refusal's text its Python heredoc writes, in
//! their files and words: `owed::settle_all` settles what this opens, whichever side opened it.
//!
//! A queue item is CLAIMED by rename into `pending-delivery/.claimed-<pid>` — a dot-name the queue's
//! listing skips — so a file queued while the drain works is either carried or left for the next one,
//! never deleted unread. What the claim still holds when it is dropped goes back to the queue: a
//! delivery destroyed by the attempt to make it is the loss this mechanism exists to prevent.
//!
//! What it does not do:
//! - read an item as anything but text: bytes that are not UTF-8 are carried with U+FFFD where the
//!   bash hook's Python would have refused the whole refusal;
//! - decide whether to refuse: that is the hook's, from what this carried and what the rulebook adds;
//! - settle a debt: `owed::commit` does, on the next call or — for a call without a `tool_use_id` —
//!   right after the print.

use std::fs;
use std::path::{Path, PathBuf};

/// The sentence a delivery is recognised by in the transcript (`DELIVERY_PHRASE`).
pub const PHRASE: &str = "was not run yet — this session is receiving";

/// What one drain took out of the queue.
#[derive(Debug)]
pub struct Claimed {
    queue: PathBuf,
    dir: PathBuf,
    /// The items carried, in the order read.
    pub names: Vec<String>,
    /// Each item's text followed by a blank line, as the payload holds it.
    pub payload: String,
    /// The person's receipts of the carried items, each followed by a line end.
    pub receipts: String,
    pub log: Vec<String>,
}

/// The queue's items: plain files whose names do not open with a dot.
fn items_of(queue: &Path) -> Vec<String> {
    let mut names: Vec<String> = fs::read_dir(queue)
        .map(|entries| {
            entries
                .flatten()
                .filter(|e| e.path().is_file())
                .map(|e| e.file_name().to_string_lossy().into_owned())
                .filter(|n| !n.starts_with('.'))
                .collect()
        })
        .unwrap_or_default();
    names.sort();
    names
}

/// Step 2 of `deliver-to-agent.sh`: every item claimed by rename and read whole; one that cannot be
/// read goes back. `None` when there is no queue.
pub fn drain(queue: &Path) -> Option<Claimed> {
    if !queue.is_dir() {
        return None;
    }
    let dir = queue.join(format!(".claimed-{}", std::process::id()));
    let _ = fs::create_dir_all(&dir);
    let mut claimed = Claimed {
        queue: queue.to_owned(),
        dir,
        names: Vec::new(),
        payload: String::new(),
        receipts: String::new(),
        log: Vec::new(),
    };
    for name in items_of(queue) {
        claimed.take(&name);
    }
    Some(claimed)
}

impl Claimed {
    fn take(&mut self, name: &str) {
        let held = self.dir.join(name);
        if fs::rename(self.queue.join(name), &held).is_err() {
            return;
        }
        let Ok(bytes) = fs::read(&held) else {
            if fs::rename(&held, self.queue.join(name)).is_err() {
                self.log.push(format!(
                    "queued item {name} could not be put back into the queue"
                ));
            }
            self.log.push(format!(
                "queued item {name} could not be read — left queued, not delivered"
            ));
            return;
        };
        self.payload.push_str(&String::from_utf8_lossy(&bytes));
        self.payload.push_str("\n\n");
        self.names.push(name.to_owned());
        let receipt = fs::read(self.queue.join(format!(".rcp-{name}"))).unwrap_or_default();
        if !receipt.is_empty() {
            self.receipts.push_str(&String::from_utf8_lossy(&receipt));
            self.receipts.push('\n');
        }
    }

    /// The debt's layout with these items in it (`open_debt`).
    pub fn into_debt(self, owed: &Path, window: &Path, rulebook: Option<RulebookDebt<'_>>) {
        open_debt(owed, window, Some(self), rulebook);
    }

    fn move_into(&self, items: &Path, ledgers: &Path) -> String {
        let mut reports = String::new();
        for name in &self.names {
            let _ = fs::rename(self.dir.join(name), items.join(name));
            for kind in [".reg-", ".kno-", ".rcp-", crate::ledger::PLACE_PREFIX] {
                for side in [&self.dir, &self.queue] {
                    let ledger = side.join(format!("{kind}{name}"));
                    if ledger.is_file() {
                        let _ = fs::rename(&ledger, ledgers.join(format!("{kind}{name}")));
                    }
                }
            }
            reports.push_str(&format!("{name}\n"));
        }
        let _ = fs::remove_dir_all(&self.dir);
        reports
    }
}

/// What a hand-over carries of the rulebook: the window's marker its arrival writes, the versions
/// that go with the marker, and — for a rulebook too wide for one call — the pages state that
/// replaces `<marker>.pages` when this page arrived, instead of the marker.
pub struct RulebookDebt<'a> {
    /// The window's marker, always named: even a middle page's debt has to say where the pages live.
    pub marker: &'a Path,
    /// The version rows that go with the marker; `None` for a page that is not the last.
    pub versions: Option<&'a Path>,
    /// The pages state the next call reads once this page arrived; `None` when this page is the last.
    pub next_page: Option<String>,
}

/// The debt's layout, as step 3 writes it before the print: the window, the carried items with
/// their ledgers and receipts from whichever side holds them, the reports' names, and the
/// rulebook's marker and versions when the rulebook went with them. `claimed` is `None` when only
/// the rulebook is handed over.
pub fn open_debt(
    owed: &Path,
    window: &Path,
    claimed: Option<Claimed>,
    rulebook: Option<RulebookDebt<'_>>,
) {
    let (items, ledgers) = (owed.join("items"), owed.join("ledgers"));
    let _ = fs::create_dir_all(&items);
    let _ = fs::create_dir_all(&ledgers);
    let _ = fs::write(owed.join("window"), window.display().to_string());
    let reports = claimed
        .map(|c| c.move_into(&items, &ledgers))
        .unwrap_or_default();
    if !reports.is_empty() {
        let _ = fs::write(owed.join("reports"), reports);
    }
    if let Some(rulebook) = rulebook {
        let _ = fs::write(owed.join("rulebook"), rulebook.marker.display().to_string());
        if let Some(versions) = rulebook
            .versions
            .filter(|v| fs::metadata(v).is_ok_and(|m| m.len() > 0))
        {
            let _ = fs::copy(versions, owed.join("rulebook.versions"));
        }
        if let Some(state) = rulebook.next_page {
            let _ = fs::write(owed.join("rulebook.pages"), state);
        }
    }
}

impl Drop for Claimed {
    /// `_restore_claim`: what the claim still holds was not handed over — back into the queue.
    fn drop(&mut self) {
        let Ok(entries) = fs::read_dir(&self.dir) else {
            return;
        };
        for entry in entries.flatten().filter(|e| e.path().is_file()) {
            let _ = fs::rename(entry.path(), self.queue.join(entry.file_name()));
        }
        let _ = fs::remove_dir(&self.dir);
    }
}

/// What one refusal hands over, for its two texts.
pub struct Handover<'a> {
    /// The tool that was refused (`TOOL_NOW`), "This tool" when unnamed.
    pub tool: &'a str,
    /// What was handed over, in words (`PARTS`).
    pub parts: &'a str,
    /// The rulebook's text and the items', each followed by a blank line.
    pub payload: &'a str,
    /// The project whose rulebook went with it, empty when none did.
    pub rulebook_project: &'a str,
    /// The program's own path, named in the provenance header.
    pub hook_self: &'a str,
}

/// The refusal's own first line: what the reader's record is asked about when the call's id cannot
/// name the result (`refusal::words_witness`). One spelling, used by `reason` as well.
pub fn sentence(handover: &Handover) -> String {
    let tool = if handover.tool.is_empty() {
        "This tool"
    } else {
        handover.tool
    };
    let parts = if handover.parts.is_empty() {
        "material"
    } else {
        handover.parts
    };
    let whose = if handover.rulebook_project.is_empty() {
        String::new()
    } else {
        format!(" (project {})", handover.rulebook_project)
    };
    format!("{tool} {PHRASE} {parts} first{whose}.")
}

/// The refusal's reason, word for word as the bash hook's heredoc writes it; `None` for an empty
/// payload.
pub fn reason(handover: &Handover) -> Option<String> {
    let body = handover.payload.trim();
    if body.is_empty() {
        return None;
    }
    let tool = if handover.tool.is_empty() {
        "This tool"
    } else {
        handover.tool
    };
    let project = handover.rulebook_project;
    let notice = crate::refusal::notice("deliver-to-agent", tool, handover.hook_self)?;
    let what = what_it_is(project);
    let sentence = sentence(handover);
    Some(format!(
        "{notice}\n\n{sentence}\n\n{body}\n\n{what}\n\
         The hook blocks only this one call and has now handed over what it held: the\n\
         same call, sent again, goes through unless more was queued meanwhile, which\n\
         arrives the same way. Nothing about your task or its data has changed."
    ))
}

/// What the handed-over text is: the rulebook whole, or a file's rules and entries.
fn what_it_is(project: &str) -> &'static str {
    if project.is_empty() {
        "That text is what the project's rules and knowledge base hold for this work:\n\
         a rule arrives whole, and an entry not shown in full says so beside its name."
    } else {
        "That text is the project's own rulebook, delivered whole — not advice, not a\n\
         summary, not a list of names."
    }
}

/// The line the operator sees: the correction of a lost delivery first, then what was handed over —
/// "confirmed on the next call" when a debt was opened — then the receipts.
pub fn operator_line(
    handover: &Handover,
    lost: Option<&str>,
    confirmed: bool,
    receipts: &str,
) -> String {
    let body = handover.payload.trim();
    let parts = if handover.parts.is_empty() {
        "material"
    } else {
        handover.parts
    };
    let tail = if confirmed {
        " — confirmed on the next call."
    } else {
        "."
    };
    let said = format!(
        "AI Council: sent {parts} to the agent ({} chars, off-screen){tail}",
        grouped(body.chars().count())
    );
    [lost.unwrap_or(""), said.as_str(), receipts.trim()]
        .into_iter()
        .filter(|line| !line.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}

/// Python's `{:,}`: thousands separated by commas.
fn grouped(n: usize) -> String {
    let digits = n.to_string();
    let mut out = String::new();
    for (i, digit) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(digit);
    }
    out
}
