//! How an agent writes its own record of a session — the file a payload's `transcript_path` names —
//! as far as the hooks read it: which line marks a compaction, which line is the agent's own call of
//! a knowledge-base tool, and what result a call got. Every form is taken from records the agent
//! itself wrote (`tests/transcripts/<agent>/`) and handed over by its dialect
//! (`hook::Dialect::transcript`), so a hook reads the record without knowing whose it is (HK
//! invariant 10).
//!
//! An agent that names its record only on some events (Copilot CLI names it on Stop) has its form
//! say where the record lies (`located`); an agent that writes its record late — after the hook of a
//! call has started — has its form say how the start of a call is recorded (`started`), and the hook
//! waits for that line before it reads (`settle`). An agent whose payload names no call (Factory
//! Droid) has its form say how a line records the start of a call of a tool with an input (`called`),
//! and the hook takes the call's id from the latest such line (`call_of`).
//!
//! What it does not do: read the record of an agent nobody recorded — that dialect has no form, and
//! a hook that needs one has nothing to judge by (the agent's `LACKS` says so); wait past `SETTLE` —
//! a record that has not caught up by then is read as it stands.

use std::io::{Read, Seek, SeekFrom};
use std::path::Path;
use std::time::{Duration, Instant};

use serde_json::Value;

use crate::env::Env;

/// One line of the record marks a compaction: what came before it is no longer in the model's context.
pub type Mark = fn(&[u8]) -> bool;

/// The inputs of the knowledge-base calls one line records as the agent's own.
pub type Asked = fn(line: &[u8], prefix: &[u8], tools: &[&str]) -> Vec<Value>;

/// Where the agent keeps the record of a session, for a payload that names none.
pub type Located = fn(env: &Env, session: &str) -> Option<String>;

/// Whether one line records the start of the call the agent calls `call`.
pub type Started = fn(line: &[u8], call: &str) -> bool;

/// The agent's id of the call one line starts, for a call of `tool` with `input`; `None` for a line
/// that starts no such call.
pub type Called = fn(line: &[u8], tool: &str, input: &Value) -> Option<String>;

/// What the agent itself said in one record — its text and its reasoning, joined by a space — and
/// `""` for a record that is not its own turn.
pub type OwnWords = fn(record: &Value) -> String;

/// How long a hook waits for a record that is written late to hold its own call's start.
pub const SETTLE: Duration = Duration::from_secs(1);

/// How much of the record's end is read while waiting: the call's start is among its last lines.
const TAIL: u64 = 256 * 1024;

#[derive(Debug)]
pub struct Form {
    pub compaction: Mark,
    /// The knowledge-base calls one line records as the agent's OWN: `<prefix><tool>` for a tool of
    /// `tools`. A line that merely names such a tool — a tool's definition, a quoted message — is none.
    pub kb_calls: fn(line: &[u8], prefix: &[u8], tools: &[&str]) -> u64,
    /// What each of those calls was ASKED — the input the agent handed the tool, and nothing else
    /// the line records about it (the shell's directory, the branch, ids). Read only for a line
    /// `kb_calls` counted.
    pub kb_inputs: Asked,
    /// The result this record holds for the call with the agent's id `call`, if it holds one.
    pub result: fn(record: &Value, call: &str) -> Option<Outcome>,
    /// The text of a result ANY record holds, without asking whose call it answers — for a client
    /// that records a refusal under a later call than the one it refused. `None` where no such
    /// shape was measured.
    pub any_result: Option<fn(record: &Value) -> Option<Outcome>>,
    /// Where the record lies when the payload does not name it; `None` where every payload does or
    /// nobody measured where it lies.
    pub located: Option<Located>,
    /// The line that starts a call, for a record the agent writes after the call's hook has started;
    /// `None` for a record that holds the call by the time its hook runs.
    pub started: Option<Started>,
    /// The agent's own words in a record, which recall counts; `None` where no record of the agent
    /// saying something in its own words was recorded.
    pub own_words: Option<OwnWords>,
    /// The call's id as the record holds it, for an agent whose payload names none; `None` where every
    /// payload of a call names it.
    pub called: Option<Called>,
}

/// The id of the latest call of `tool` with `input` in the end of the record at `path` — the call a
/// hook runs for, when the agent writes a call before its hooks run. `None` when the record holds none.
pub fn call_of(path: &Path, called: Called, tool: &str, input: &Value) -> Option<String> {
    tail(path)
        .split(|b| *b == b'\n')
        .rev()
        .find_map(|line| called(line, tool, input))
}

/// Wait, up to `limit`, until the record at `path` holds the start of `call` — everything the agent
/// did before the call is in the record then. `false` when the wait ran out.
pub fn settle(path: &Path, started: Started, call: &str, limit: Duration) -> bool {
    let deadline = Instant::now() + limit;
    loop {
        if tail(path)
            .split(|b| *b == b'\n')
            .any(|line| started(line, call))
        {
            return true;
        }
        if Instant::now() >= deadline {
            return false;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}

/// The last `TAIL` bytes of the file, or nothing when it cannot be read.
fn tail(path: &Path) -> Vec<u8> {
    let Ok(mut file) = std::fs::File::open(path) else {
        return Vec::new();
    };
    let size = file.metadata().map_or(0, |meta| meta.len());
    let _ = file.seek(SeekFrom::Start(size.saturating_sub(TAIL)));
    let mut bytes = Vec::new();
    let _ = file.read_to_end(&mut bytes);
    bytes
}

/// What a call got, as the agent recorded it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Outcome {
    /// A hook refused the call (it did not run), as opposed to a call that ran or failed by itself.
    pub refused: bool,
    /// What the model was handed, past the words the agent puts around a hook's reason.
    pub text: String,
}
