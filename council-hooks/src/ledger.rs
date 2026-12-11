//! What the context hook records once a render's text has reached the reader, and where it parks a
//! text too large for the channel — `hook_commit_convention_ledger`, `hook_commit_knowledge_ledger`,
//! `hook_file_render_report` and the queue block of `context.sh`, in their files: the bash drain
//! (`deliver-to-agent.sh`) and the report sender read what this writes.
//!
//! A ledger is committed by whoever put the text in front of the agent, never while the answer is
//! built (`knowledge/decision/48c4696829604f0290b9e3270c3526f2`): a parked text carries its ledgers
//! and receipt under dot-names the drain's glob cannot see, and they are committed when it is handed
//! over. Failure costs a repeat, never a loss.
//!
//! What it does not do: read a convention ledger's last line when it has no line end — `while read`
//! skips it, and so does this; the knowledge ledger's `awk` reads it, and so does this.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;

use crate::render::Rendered;

/// `hook_commit_convention_ledger`: each rule key the render delivered, `<key> <now>`, appended to
/// the window's `conventions-delivered`.
pub fn commit_conventions(ledger: &str, window: &Path, now: i64) {
    let lines: String = ledger
        .split_inclusive('\n')
        .filter(|line| line.ends_with('\n'))
        .filter_map(|line| line.split_whitespace().next())
        .map(|key| format!("{key} {now}\n"))
        .collect();
    append(&window.join("conventions-delivered"), &lines);
}

/// `hook_commit_knowledge_ledger`: each entry's fqn to `knowledge-shown`; an entry shown whole also
/// to `knowledge-whole` as `<now> <key> <fqn>`.
pub fn commit_knowledge(ledger: &str, window: &Path, now: i64) {
    let (mut shown, mut whole) = (String::new(), String::new());
    for line in ledger.lines() {
        let mut fields = line.split_whitespace();
        let Some(fqn) = fields.next() else { continue };
        shown.push_str(&format!("{fqn}\n"));
        if let Some(key) = fields.next() {
            whole.push_str(&format!("{now} {key} {fqn}\n"));
        }
    }
    append(&window.join("knowledge-shown"), &shown);
    append(&window.join("knowledge-whole"), &whole);
}

fn append(file: &Path, text: &str) {
    if text.is_empty() {
        return;
    }
    if let Ok(mut out) = OpenOptions::new().create(true).append(true).open(file) {
        let _ = out.write_all(text.as_bytes());
    }
}

/// `hook_file_render_report REPORT DEST NAME`: the report to `<dest>/<name>.json`, nothing for an
/// empty one. Written beside and renamed in, so the sender — which claims the whole directory by a
/// rename — never takes half a file.
pub fn file_render_report(report: &str, dest: &Path, name: &str) {
    if report.is_empty() || name.is_empty() || fs::create_dir_all(dest).is_err() {
        return;
    }
    let Some(beside) = dest.parent() else { return };
    let partial = beside.join(format!(".report-{name}.{}", std::process::id()));
    if fs::write(&partial, report).is_ok()
        && fs::rename(&partial, dest.join(format!("{name}.json"))).is_err()
    {
        let _ = fs::remove_file(&partial);
    }
}

/// The queue block of `context.sh`: `rendered`'s text parked whole as `<queue>/<item>` for the drain,
/// its ledgers and receipt beside it as `.reg-`, `.kno-` and `.rcp-<item>` (whatever an earlier,
/// undrained render of the same file parked there goes first). `false` when the text could not be
/// parked — the caller then prints it inline.
pub fn park(queue: &Path, item: &str, text: &str, rendered: &Rendered) -> bool {
    if fs::create_dir_all(queue).is_err()
        || fs::write(queue.join(item), format!("{text}\n")).is_err()
    {
        return false;
    }
    let beside = |prefix: &str| queue.join(format!("{prefix}{item}"));
    for prefix in [".reg-", ".kno-", ".rcp-"] {
        let _ = fs::remove_file(beside(prefix));
    }
    for (prefix, content) in [
        (".reg-", &rendered.conventions),
        (".kno-", &rendered.knowledge),
        (".rcp-", &rendered.receipt),
    ] {
        if !content.is_empty() {
            let _ = fs::write(beside(prefix), content);
        }
    }
    true
}
