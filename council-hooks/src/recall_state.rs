//! The tally recall keeps between calls, and the two candidates it offers — the second half of
//! `recall-trigger.sh`'s engine (bash@e51b74dd), ported rule for rule (HK-3.2). The rules and the
//! defects each one closes are in that script and in
//! `knowledge/changelog/f05e9075fc144fa7858a961a9fd1489d`; `recall_count` holds what is counted.
//!
//! What it keeps, per agent and project, beside the engine's own files: the byte offset read to, a
//! fingerprint of the 64 bytes before it (a file replaced under the same path is read again, not
//! mid-record), the compaction windows passed, the tally with the agent's first spelling of each
//! key, the entries met and when, and the terms tried. A compaction — the line the agent's record
//! marks one with, and the agent's own words, are the record's form (`Settings::compaction`,
//! `Settings::own_words`) — starts a new window: the tally, the meetings and the tried terms end
//! there, and so does what was shown.
//!
//! What it does not do: ask the base, or write `shown` and `tried` for an answer — the hook does,
//! after each query. A state written by another version is not trusted (`Settings::version`).

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};

use crate::recall_count::{identifiers, key_of, known_fqns};
use crate::transcript::{Mark, OwnWords};

const ANCHOR_WINDOW: u64 = 64;

/// The engine's files in an agent's directory, for one project.
pub struct Files {
    pub offset: PathBuf,
    pub counts: PathBuf,
    pub shown: PathBuf,
    pub met: PathBuf,
    pub tried: PathBuf,
    pub pos: PathBuf,
}

impl Files {
    pub fn of(dir: &Path, project: &str) -> Self {
        let file = |name: &str| dir.join(format!("recall-{name}-{project}"));
        Self {
            offset: file("offset"),
            counts: file("counts"),
            shown: file("shown"),
            met: file("met"),
            tried: file("tried"),
            pos: file("pos"),
        }
    }
}

pub struct Settings {
    /// Own uses before a term is offered (`max(1, …)`).
    pub threshold: u64,
    /// How long a meeting or a try counts, in the agent's own turns.
    pub met_window: i64,
    /// The version of the code that writes the state; empty is never a match.
    pub version: String,
    /// `recall_count::branch_words` of the working branch.
    pub branch: Vec<String>,
    /// The line of the agent's record that marks a compaction (`transcript::Form::compaction`).
    pub compaction: Mark,
    /// The agent's own words in one record of it (`transcript::Form::own_words`).
    pub own_words: OwnWords,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Candidate {
    pub key: String,
    pub uses: u64,
    pub spelling: String,
}

/// The engine's three lines: the candidates, the entries met inside the window, the current turn.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Reading {
    pub candidates: Vec<Candidate>,
    pub recent: Vec<String>,
    pub turn: i64,
}

/// What was read so far and what it amounted to.
#[derive(Default)]
struct Tally {
    counts: Map<String, Value>,
    spelling: Map<String, Value>,
    met: Map<String, Value>,
    tried: Map<String, Value>,
}

impl Tally {
    fn clear(&mut self) {
        *self = Self::default();
    }
}

struct Position {
    start: u64,
    was: u64,
    anchor: String,
    windows: u64,
    code: String,
}

fn read_json(path: &Path) -> Value {
    fs::read_to_string(path)
        .ok()
        .and_then(|t| serde_json::from_str(&t).ok())
        .unwrap_or(Value::Null)
}

fn int(value: &Value) -> Option<i64> {
    value
        .as_i64()
        .or_else(|| value.as_str().and_then(|s| s.trim().parse().ok()))
}

fn object(value: Option<&Value>) -> Map<String, Value> {
    value
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default()
}

/// The tally as stored, and the turns counted when it was.
fn load_tally(files: &Files) -> (Tally, i64) {
    let stored = read_json(&files.counts);
    let mut tally = Tally {
        counts: object(stored.get("counts")),
        spelling: object(stored.get("spelling")),
        ..Tally::default()
    };
    let met = read_json(&files.met);
    let mut turns = 0;
    if let Some(entries) = met.get("met").and_then(Value::as_object) {
        turns = met.get("turns").and_then(int).unwrap_or(0).max(0);
        for (fqn, when) in entries {
            if let Some(when) = int(when) {
                tally.met.insert(fqn.clone(), json!(when));
            }
        }
    }
    tally.tried = load_tried(&files.tried);
    (tally, turns)
}

/// `term<TAB>turn<TAB>uses` lines, the last one for a term winning.
fn load_tried(path: &Path) -> Map<String, Value> {
    let mut tried = Map::new();
    for row in fs::read_to_string(path).unwrap_or_default().lines() {
        let parts: Vec<&str> = row.split('\t').collect();
        let [term, turn, uses] = parts[..] else {
            continue;
        };
        if let (false, Ok(turn), Ok(uses)) =
            (term.is_empty(), turn.parse::<i64>(), uses.parse::<u64>())
        {
            tried.insert(term.to_owned(), json!([turn, uses]));
        }
    }
    tried
}

fn load_position(files: &Files) -> Position {
    let state = read_json(&files.offset);
    let number = |key: &str| {
        state
            .get(key)
            .and_then(int)
            .map_or(0, |n| n.max(0).unsigned_abs())
    };
    let (start, was) = match (state.get("offset").map(int), state.get("size").map(int)) {
        (Some(None), _) | (_, Some(None)) => (0, 0),
        _ => (number("offset"), number("size")),
    };
    let text = |key: &str| {
        state
            .get(key)
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned()
    };
    Position {
        start,
        was,
        anchor: text("anchor"),
        windows: number("windows"),
        code: text("code"),
    }
}

/// A fingerprint of the 64 bytes before `offset` (`""` under 64).
fn anchor_at(bytes: &[u8], offset: u64) -> String {
    if offset < ANCHOR_WINDOW || offset > bytes.len() as u64 {
        return String::new();
    }
    let window = &bytes[(offset - ANCHOR_WINDOW) as usize..offset as usize];
    let digest = ring::digest::digest(&ring::digest::SHA256, window);
    digest.as_ref()[..8]
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// Read the transcript on from where the state stopped, keep the tally, and answer the engine's
/// three lines; `None` when the transcript cannot be read.
pub fn read(transcript: &Path, files: &Files, settings: &Settings) -> Option<Reading> {
    let (mut tally, turns_before) = load_tally(files);
    let mut at = load_position(files);
    let windows_before = at.windows;
    let size = fs::metadata(transcript).ok()?.len();
    let bytes = fs::read(transcript).ok()?;
    let windows = trusted_start(&mut at, &mut tally, (settings, size, &bytes));
    let start = at.start.min(bytes.len() as u64) as usize;
    let mut walk = Walk {
        tally,
        fresh: turns_before,
        windows,
        settings,
    };
    walk.lines(&bytes[start..]);
    let end = bytes.len() as u64;
    write_state(
        files,
        &walk,
        json!({"offset": end, "size": size, "anchor": anchor_at(&bytes, end),
                                     "code": settings.version, "windows": walk.windows}),
    );
    if walk.windows > windows_before {
        let _ = fs::write(&files.shown, "");
    }
    Some(walk.select(files))
}

/// Where reading may go on from, and the windows already passed there: the stored offset unless
/// another version wrote it, the file shrank under it, or the bytes before it are not the ones it
/// was taken at — each of which starts over and drops the tally of the bytes about to be read
/// again. The turns counted are kept: a meeting recorded earlier stays comparable.
fn trusted_start(
    at: &mut Position,
    tally: &mut Tally,
    (settings, size, bytes): (&Settings, u64, &[u8]),
) -> u64 {
    let windows_before = at.windows;
    if settings.version.is_empty() || at.code != settings.version {
        (at.start, at.was, at.anchor) = (0, 0, String::new());
        tally.clear();
    }
    if at.start > size || size < at.was {
        at.start = 0;
        tally.clear();
    }
    let mut windows = if at.start > 0 { windows_before } else { 0 };
    if at.start > 0 && !at.anchor.is_empty() && anchor_at(bytes, at.start) != at.anchor {
        (at.start, windows) = (0, 0);
        tally.clear();
    }
    windows
}

/// One pass over the new lines.
struct Walk<'a> {
    tally: Tally,
    fresh: i64,
    windows: u64,
    settings: &'a Settings,
}

impl Walk<'_> {
    fn lines(&mut self, bytes: &[u8]) {
        for raw in bytes.split_inclusive(|b| *b == b'\n') {
            let text: String = raw.utf8_chunks().map(|chunk| chunk.valid()).collect();
            let Ok(record @ Value::Object(_)) = serde_json::from_str::<Value>(&text) else {
                continue;
            };
            if (self.settings.compaction)(raw) {
                self.windows += 1;
                self.tally.clear();
                continue;
            }
            self.record(&record, &text);
        }
    }

    fn record(&mut self, record: &Value, raw: &str) {
        let words = (self.settings.own_words)(record);
        if words.is_empty() {
            for fqn in known_fqns(raw) {
                self.tally.met.insert(fqn.to_owned(), json!(self.fresh));
            }
            return;
        }
        self.fresh += 1;
        for token in identifiers(&words) {
            let Some(key) = key_of(token, &self.settings.branch) else {
                continue;
            };
            let n = self
                .tally
                .counts
                .get(&key)
                .and_then(Value::as_u64)
                .unwrap_or(0);
            self.tally.counts.insert(key.clone(), json!(n + 1));
            if token.to_lowercase() == key && !self.tally.spelling.contains_key(&key) {
                self.tally.spelling.insert(key, json!(token));
            }
        }
    }

    fn inside(&self, turn: i64) -> bool {
        self.fresh - turn <= self.settings.met_window
    }

    fn uses(&self, key: &str) -> u64 {
        self.tally
            .counts
            .get(key)
            .and_then(Value::as_u64)
            .unwrap_or(0)
    }

    /// Tried inside the window, and not said another threshold of times since.
    fn stepped_aside(&self, key: &str) -> bool {
        let Some(tried) = self.tally.tried.get(key) else {
            return false;
        };
        let (turn, uses) = (
            tried[0].as_i64().unwrap_or(0),
            tried[1].as_u64().unwrap_or(0),
        );
        self.inside(turn) && self.uses(key) < uses + self.settings.threshold
    }

    /// The two strongest terms not shown and not stepped aside, the earlier first on a tie.
    fn select(&self, files: &Files) -> Reading {
        let shown = shown_in(files);
        let mut ready: Vec<&String> = self
            .tally
            .counts
            .keys()
            .filter(|key| {
                self.uses(key) >= self.settings.threshold
                    && !shown.contains(key)
                    && !self.stepped_aside(key)
            })
            .collect();
        ready.sort_by_key(|key| std::cmp::Reverse(self.uses(key)));
        Reading {
            candidates: ready
                .into_iter()
                .take(2)
                .map(|key| self.candidate(key))
                .collect(),
            recent: self.recent(),
            turn: self.fresh,
        }
    }

    fn candidate(&self, key: &str) -> Candidate {
        let spelling = self.tally.spelling.get(key).and_then(Value::as_str);
        Candidate {
            key: key.to_owned(),
            uses: self.uses(key),
            spelling: spelling.unwrap_or(key).to_owned(),
        }
    }

    /// The entries met inside the window, sorted.
    fn recent(&self) -> Vec<String> {
        let mut recent: Vec<String> = self
            .tally
            .met
            .iter()
            .filter(|(_, when)| when.as_i64().is_some_and(|w| self.inside(w)))
            .map(|(fqn, _)| fqn.clone())
            .collect();
        recent.sort();
        recent
    }
}

/// What the hook has shown in this window, one key a line.
fn shown_in(files: &Files) -> Vec<String> {
    let text = fs::read_to_string(&files.shown).unwrap_or_default();
    text.lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .map(str::to_owned)
        .collect()
}

/// The state after a pass: meetings and tries still inside the window, the tally, the position.
fn write_state(files: &Files, walk: &Walk, position: Value) {
    let met: Map<String, Value> = walk
        .tally
        .met
        .iter()
        .filter(|(_, w)| w.as_i64().is_some_and(|w| walk.inside(w)))
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    let tried: String = walk
        .tally
        .tried
        .iter()
        .filter(|(_, t)| t[0].as_i64().is_some_and(|turn| walk.inside(turn)))
        .map(|(key, t)| format!("{key}\t{}\t{}\n", t[0], t[1]))
        .collect();
    let end = position["offset"].clone();
    let _ = fs::write(&files.offset, position.to_string());
    let _ = fs::write(&files.pos, end.to_string());
    let _ = fs::write(
        &files.met,
        json!({"turns": walk.fresh, "met": met}).to_string(),
    );
    let _ = fs::write(
        &files.counts,
        json!({"counts": walk.tally.counts, "spelling": walk.tally.spelling}).to_string(),
    );
    let _ = fs::write(&files.tried, tried);
}
