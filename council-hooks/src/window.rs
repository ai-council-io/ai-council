//! The window a reader holds, as `common.sh` keeps it: `hook_agent_dir`, `hook_agent_transcript`
//! and `hook_window_dir`. A subagent shares its parent's session, so its state sits in
//! `<session>/agents/<id>/`; what a window HOLDS (the rulebook marker, the rule and knowledge
//! ledgers, the per-file throttle) lives in `<agent dir>/window-<N>`, N counting the
//! `compact_boundary` records that entered the reader's OWN transcript since its state began — a
//! compaction starts an empty directory, nothing is deleted.
//!
//! The scan record `<agent dir>/window-scan` (`<offset> <epoch> <fingerprint>`) is shared with the
//! bash hooks, so both keep it in one format: the fingerprint is POSIX `cksum` of the last 64 bytes
//! before the offset (`empty` at 0). A transcript that shrank or whose bytes before the offset
//! changed was rewritten, and that opens a new window too.
//!
//! What it does not do: see a compaction whose marker is torn across two reads; keep a writer
//! that lost a race from setting the number back by one for one call (the next call restores it).

use std::fs;
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

use crate::state;
use crate::transcript::Mark;

const SCAN: &str = "window-scan";

/// `_hook_is_plain_name`: letters, digits, `_` and `-`, and not `.` or `..`.
pub fn is_plain_name(name: &str) -> bool {
    !name.is_empty()
        && name != "."
        && name != ".."
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

/// `hook_agent_dir SESSION AGENT`: the session's directory for the main agent (no id), else
/// `agents/<id>` under it — `_unnamed` for an id that is not a plain name.
pub fn agent_dir(root: &Path, session: &str, agent: &str) -> Option<PathBuf> {
    let dir = state::ensure_session_dir(root, session).ok()?;
    if agent.is_empty() {
        return Some(dir);
    }
    let name = if is_plain_name(agent) {
        agent
    } else {
        "_unnamed"
    };
    let dir = dir.join("agents").join(name);
    let _ = fs::create_dir_all(&dir);
    Some(dir)
}

/// `hook_agent_transcript TRANSCRIPT AGENT`: a subagent's own transcript beside its parent's.
pub fn agent_transcript(transcript: &str, agent: &str) -> String {
    if transcript.is_empty() || agent.is_empty() {
        return transcript.to_owned();
    }
    let name = if is_plain_name(agent) {
        agent
    } else {
        "_unnamed"
    };
    let stem = transcript.strip_suffix(".jsonl").unwrap_or(transcript);
    format!("{stem}/subagents/agent-{name}.jsonl")
}

/// A reader's own transcript (`agent_transcript`, "" for none) and the line its agent marks a
/// compaction with (`hook::Hook::compaction`).
#[derive(Debug, Clone, Copy)]
pub struct Transcript<'a> {
    pub path: &'a str,
    pub mark: Option<Mark>,
}

/// `hook_window_dir SESSION AGENT TRANSCRIPT`: the directory of the reader's current window.
pub fn window_dir(root: &Path, session: &str, agent: &str, own: Transcript) -> Option<PathBuf> {
    let (transcript, mark) = (own.path, own.mark);
    let agent_dir = agent_dir(root, session, agent)?;
    let scan = agent_dir.join(SCAN);
    let (offset, mut epoch, fingerprint) = read_scan(&scan);
    let file = Path::new(transcript);
    if !transcript.is_empty() && file.is_file() {
        // Only the 64 bytes before each offset and what the transcript gained are read: a reader's
        // transcript grows to gigabytes, and this runs on every hook call.
        let size = fs::metadata(file).map_or(0, |meta| meta.len());
        if !scan.is_file() {
            migrate(&agent_dir);
            record(&scan, size, 0, &fingerprint_at(file, size));
        } else if size != offset {
            if size < offset || fingerprint_at(file, offset) != fingerprint {
                epoch += 1;
            } else {
                epoch += mark.map_or(0, |mark| compactions_from(file, offset, mark));
            }
            record(&scan, size, epoch, &fingerprint_at(file, size));
        }
    } else if !transcript.is_empty() && !scan.is_file() {
        // Named, not yet written: everything the transcript will hold happened after.
        migrate(&agent_dir);
        record(&scan, 0, 0, "empty");
    }
    let dir = agent_dir.join(format!("window-{epoch}"));
    let _ = fs::create_dir_all(&dir);
    Some(dir)
}

/// The scan record; a field that is not a number reads as 0, as `_hook_is_number` makes it.
fn read_scan(scan: &Path) -> (u64, u64, String) {
    let text = fs::read_to_string(scan).unwrap_or_default();
    let line = text.lines().next().unwrap_or("");
    let mut words = line.split_whitespace();
    let number = |word: Option<&str>| {
        word.filter(|w| w.bytes().all(|b| b.is_ascii_digit()))
            .and_then(|w| w.parse().ok())
            .unwrap_or(0)
    };
    let offset = number(words.next());
    let epoch = number(words.next());
    let rest: Vec<&str> = words.collect();
    (offset, epoch, rest.join(" "))
}

/// `_hook_window_record`: replaced only by a reader that got further into the transcript.
fn record(scan: &Path, offset: u64, epoch: u64, fingerprint: &str) {
    if let Ok(text) = fs::read_to_string(scan) {
        let stored = text.split_whitespace().next().unwrap_or("");
        if stored.bytes().all(|b| b.is_ascii_digit())
            && stored.parse::<u64>().is_ok_and(|s| s > offset)
        {
            return;
        }
    }
    let partial = scan.with_file_name(format!("{SCAN}.{}", std::process::id()));
    if fs::write(&partial, format!("{offset} {epoch} {fingerprint}\n")).is_ok()
        && fs::rename(&partial, scan).is_err()
    {
        let _ = fs::remove_file(&partial);
    }
}

/// `_hook_window_migrate`: agent-level state from before windows moves into `window-0`, once; a
/// `*.claim` stays where it is — it guards a fetch in flight.
fn migrate(agent_dir: &Path) {
    let dest = agent_dir.join("window-0");
    let _ = fs::create_dir_all(&dest);
    let Ok(entries) = fs::read_dir(agent_dir) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        let named = matches!(
            name.as_str(),
            "conventions-delivered" | "knowledge-shown" | "seen"
        );
        if !(named || name.starts_with("rulebook-")) || name.ends_with(".claim") {
            continue;
        }
        if !dest.join(&name).exists() {
            let _ = fs::rename(entry.path(), dest.join(&name));
        }
    }
}

/// `_hook_window_fingerprint`: `cksum` of the last 64 bytes before `end`, `empty` at 0. A file
/// that cannot be read there reads as `empty`, as an unread file always has.
fn fingerprint_at(file: &Path, end: u64) -> String {
    if end == 0 {
        return "empty".to_owned();
    }
    let start = end.saturating_sub(64);
    let mut tail = Vec::with_capacity(64);
    if let Ok(mut opened) = fs::File::open(file) {
        if opened.seek(SeekFrom::Start(start)).is_ok() {
            let _ = opened.take(end - start).read_to_end(&mut tail);
        }
    }
    if tail.is_empty() {
        return "empty".to_owned();
    }
    cksum(&tail).to_string()
}

/// The LINES of the transcript from `offset` on that `mark` says carry a compaction, read a line at
/// a time.
fn compactions_from(file: &Path, offset: u64, mark: Mark) -> u64 {
    let Ok(mut opened) = fs::File::open(file) else {
        return 0;
    };
    if opened.seek(SeekFrom::Start(offset)).is_err() {
        return 0;
    }
    BufReader::new(opened)
        .split(b'\n')
        .map_while(Result::ok)
        .filter(|line| mark(line))
        .count() as u64
}

/// POSIX `cksum`: CRC-32 (0x04C11DB7, most significant bit first) over the data and then its
/// length, least significant byte first, complemented.
pub fn cksum(data: &[u8]) -> u32 {
    let table = crc_table();
    let step = |crc: u32, byte: u8| (crc << 8) ^ table[usize::from((crc >> 24) as u8 ^ byte)];
    let mut crc = data.iter().fold(0u32, |crc, &b| step(crc, b));
    let mut len = data.len();
    while len > 0 {
        crc = step(crc, (len & 0xff) as u8);
        len >>= 8;
    }
    !crc
}

fn crc_table() -> [u32; 256] {
    let mut table = [0u32; 256];
    for (i, slot) in table.iter_mut().enumerate() {
        let mut c = (i as u32) << 24;
        for _ in 0..8 {
            c = if c & 0x8000_0000 != 0 {
                (c << 1) ^ 0x04C1_1DB7
            } else {
                c << 1
            };
        }
        *slot = c;
    }
    table
}
