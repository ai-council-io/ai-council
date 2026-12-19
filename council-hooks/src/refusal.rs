//! A refusal is a DEBT until the reader's own transcript shows it arrived: `hook_owed_dir`,
//! `hook_owe_refusal`, `hook_owed_refusals` and `hook_refusal_verdict` of `common.sh`, with the
//! witness `refusal_witness.py` and the provenance header `refusal_provenance.py` they run, in their
//! files and words — a bash hook beside the program settles a debt the program opened, and the other
//! way round.
//!
//! Two hooks refuse on PreToolUse and the client runs them in PARALLEL, but it carries ONE
//! `permissionDecisionReason` to the model; a hook that booked its own text as delivered was then
//! wrong about the only thing it exists to do (`knowledge/note/b59b3d29b7a44d5f80e3cccdb5c4019f`).
//! A debt is keyed by the call's `tool_use_id` — unique to one call, written by the client on the
//! call and on its result — and kept under the AGENT, so a subagent's debt is settled by its own
//! transcript, and per HOOK, so each settles only what it opened.
//!
//! A client that records the refusal under a LATER call than the one it refused (Codex 0.177.1 hands
//! it back through the cell's `wait`) is witnessed by the refusal's own words: the debt carries its
//! first line and the record's size when it was opened, and `words_witness` reads only what the
//! record gained after that.
//!
//! What it does not do:
//! - say which hook the client keeps when two refuse — that is the client's choice;
//! - see a refusal the client recorded in another shape than the one measured (a `tool_result` for
//!   the id with `is_error`, opening with `PreToolUse:<Tool> hook error: `) — every answer is then
//!   `Lost`, and the material is handed over again: a repeat, never a loss;
//! - tell "not written yet" from "never will be" — both are `Unknown`, and the caller bounds the wait;
//! - look further back than `MAX_SCAN` bytes from the end of the transcript: a result beyond reads
//!   `Unknown`, because "not looked at" is not evidence;
//! - order the debts as bash's glob does under a locale: names are call ids, plain ASCII, and are
//!   listed by byte order.

use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

use serde_json::Value;

use crate::transcript::Form;
use crate::window;

/// What a refusal opens with, after the client's prefix: `refusal_provenance.NOTICE_OPENING`.
pub const NOTICE_OPENING: &str = "[AI Council hook notice";
/// `refusal_witness._MAX_SCAN`: how far back from the end of the transcript the witness reads.
pub const MAX_SCAN: u64 = 1 << 20;

/// The debt's copy of the refusal's own first line, and the transcript's size when the debt was
/// opened. Written by the hook that prints the refusal; read by the witness that cannot name the call
/// by its id (`words_witness`).
pub(crate) const SENTENCE: &str = "sentence";
pub(crate) const TRANSCRIPT_AT: &str = "transcript_at";

/// What the reader's transcript says about one debt.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    /// A result for the call carries this hook's sentence: the refusal reached the model.
    Arrived,
    /// A result for the call carries something else: another hook's text, or the call ran.
    Lost,
    /// No result for the call where the witness looked, or nothing could be read.
    Unknown,
}

/// Whose debts: one reader (session and agent) under the state root, and the hook that opened them.
#[derive(Debug, Clone, Copy)]
pub struct Debtor<'a> {
    pub root: &'a Path,
    pub session: &'a str,
    pub agent: &'a str,
    pub who: &'a str,
}

impl Debtor<'_> {
    /// `hook_owed_dir SESSION AGENT WHO`: where this reader's unsettled refusals of the hook live.
    pub fn dir(&self) -> Option<PathBuf> {
        if !window::is_plain_name(self.who) {
            return None;
        }
        let agent_dir = window::agent_dir(self.root, self.session, self.agent)?;
        Some(agent_dir.join(format!("owed-{}", self.who)))
    }

    /// `hook_owe_refusal SESSION AGENT WHO CALL PHRASE`: a debt opened for the refusal about to be
    /// printed on `call`, recorded BEFORE the print — a hook that dies between the two leaves a debt
    /// the witness then finds unpaid, and the material goes back; recording after would lose it.
    /// Nothing is owed without a usable call id: such a call cannot be asked about later.
    pub fn owe(&self, call: &str, phrase: &str) -> Option<PathBuf> {
        owe_in(&self.dir()?, call, phrase)
    }

    /// `hook_owed_refusals SESSION AGENT WHO`: every unsettled debt of this reader.
    pub fn owed(&self) -> Vec<PathBuf> {
        let Some(base) = self.dir() else {
            return Vec::new();
        };
        let mut found: Vec<PathBuf> = fs::read_dir(&base)
            .map(|entries| {
                entries
                    .flatten()
                    .map(|e| e.path())
                    .filter(|p| p.is_dir())
                    .collect()
            })
            .unwrap_or_default();
        found.sort();
        found
    }
}

/// Record a refusal in a caller-owned debt directory.
pub(crate) fn owe_in(base: &Path, call: &str, phrase: &str) -> Option<PathBuf> {
    if phrase.is_empty() || !window::is_plain_name(call) {
        return None;
    }
    let dir = base.join(call);
    fs::create_dir_all(&dir).ok()?;
    fs::write(dir.join("phrase"), phrase).ok()?;
    Some(dir)
}

/// `hook_refusal_verdict OWED TRANSCRIPT`: the verdict, and how many times it has been `Unknown`,
/// this time included, read in the record as `form` says the reader's agent writes it (`None`: an
/// agent nobody recorded — every answer is `Unknown`). The caller bounds a run of `Unknown` —
/// differently for each hook.
pub fn verdict(owed: &Path, transcript: &str, form: Option<&Form>) -> (Verdict, u32) {
    if !owed.is_dir() {
        return (Verdict::Unknown, 0);
    }
    let unknowns = count_in(&owed.join("unknowns"));
    let phrase = first_line(&owed.join("phrase"));
    let unreadable = transcript.is_empty() || !Path::new(transcript).is_file();
    let seen = match form {
        Some(form) if !phrase.is_empty() && !unreadable => {
            witness(Path::new(transcript), &call_of(owed), &phrase, form)
        }
        _ => Verdict::Unknown,
    };
    if seen != Verdict::Unknown {
        return (seen, unknowns);
    }
    if let Some(form) = form {
        if let Some(seen) = words_witness(owed, Path::new(transcript), form) {
            return (seen, unknowns);
        }
    }
    let _ = fs::write(owed.join("unknowns"), (unknowns + 1).to_string());
    (Verdict::Unknown, unknowns + 1)
}

/// The verdict the reader's own record gives by the refusal's WORDS, for a client that does not
/// name the result of a refused call by the id it handed the hook (Codex 0.177.1 hands the id of an
/// inner item; the refusal comes back under the cell's later `wait` call). Reads only what the record
/// gained AFTER the debt was opened (`transcript_at`), so a sentence already in the record is not
/// this debt's receipt.
fn words_witness(owed: &Path, transcript: &Path, form: &Form) -> Option<Verdict> {
    let any = form.any_result?;
    let sentence = first_line(&owed.join(SENTENCE));
    if sentence.is_empty() {
        return None;
    }
    let at: u64 = first_line(&owed.join(TRANSCRIPT_AT)).parse().ok()?;
    let end = fs::metadata(transcript).ok()?.len();
    if at > end {
        return None;
    }
    let floor = at.max(end.saturating_sub(MAX_SCAN));
    for line in lines_between(transcript, floor, end)? {
        let Ok(record) = serde_json::from_str::<Value>(&line) else {
            continue;
        };
        let Some(outcome) = any(&record) else {
            continue;
        };
        if let Some(body) = carrier_at(&outcome.text) {
            if body.lines().next().unwrap_or("").trim() == sentence.trim() {
                return Some(Verdict::Arrived);
            }
        }
    }
    None
}

fn call_of(owed: &Path) -> String {
    owed.file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default()
}

/// `read -r` of the file's first line, empty when there is none.
fn first_line(file: &Path) -> String {
    let text = fs::read_to_string(file).unwrap_or_default();
    text.split('\n').next().unwrap_or("").to_owned()
}

/// `_hook_is_number` on the first line, else 0.
fn count_in(file: &Path) -> u32 {
    let line = first_line(file);
    if line.is_empty() || !line.bytes().all(|b| b.is_ascii_digit()) {
        return 0;
    }
    line.parse().unwrap_or(0)
}

/// `refusal_witness.verdict`: the LAST result for `call` in the transcript's tail decides — a hook's
/// refusal whose first line, past the client's words and the provenance header, holds the phrase
/// (further down is the delivered material quoting itself, not evidence).
pub fn witness(transcript: &Path, call: &str, phrase: &str, form: &Form) -> Verdict {
    let Some(tail) = tail_lines(transcript, MAX_SCAN) else {
        return Verdict::Unknown;
    };
    for line in tail.iter().rev() {
        if !line.contains(call) {
            continue;
        }
        let Ok(record) = serde_json::from_str::<Value>(line) else {
            continue;
        };
        if let Some(outcome) = (form.result)(&record, call) {
            let first = carrier(&outcome.text);
            let carries = first.split('\n').next().unwrap_or("").contains(phrase);
            return if outcome.refused && carries {
                Verdict::Arrived
            } else {
                Verdict::Lost
            };
        }
    }
    Verdict::Unknown
}

/// The non-empty lines of the file's last `budget` bytes; a line the window cuts is left out, as
/// `_lines_backwards` leaves it out.
fn tail_lines(path: &Path, budget: u64) -> Option<Vec<String>> {
    let mut file = fs::File::open(path).ok()?;
    let end = file.seek(SeekFrom::End(0)).ok()?;
    let floor = end.saturating_sub(budget);
    file.seek(SeekFrom::Start(floor)).ok()?;
    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes).ok()?;
    let text = String::from_utf8_lossy(&bytes);
    let mut lines: Vec<String> = text.split('\n').map(str::to_owned).collect();
    if floor > 0 && !lines.is_empty() {
        lines.remove(0);
    }
    Some(lines.into_iter().filter(|line| !line.is_empty()).collect())
}

/// The non-empty lines of the file between `floor` and `end`; a line the window cuts at `floor` is
/// left out, as a partially read line can only mislead the witness.
fn lines_between(path: &Path, floor: u64, end: u64) -> Option<Vec<String>> {
    let mut file = fs::File::open(path).ok()?;
    file.seek(SeekFrom::Start(floor)).ok()?;
    let mut bytes = Vec::new();
    file.take(end.saturating_sub(floor))
        .read_to_end(&mut bytes)
        .ok()?;
    let text = String::from_utf8_lossy(&bytes);
    let mut lines: Vec<String> = text.split('\n').map(str::to_owned).collect();
    if floor > 0 && !lines.is_empty() {
        lines.remove(0);
    }
    Some(lines.into_iter().filter(|line| !line.is_empty()).collect())
}

/// `_text_of`: a block's text, as a string or as the text parts of a list.
pub fn text_of(block: &Value) -> String {
    match block.get("content") {
        Some(Value::String(text)) => text.clone(),
        Some(Value::Array(parts)) => parts
            .iter()
            .filter_map(|part| part.as_object())
            .map(|part| match part.get("text") {
                Some(Value::String(text)) => text.clone(),
                Some(other) => other.to_string(),
                None => String::new(),
            })
            .collect(),
        _ => String::new(),
    }
}

/// `refusal_provenance.carrier`: a refusal's text from the sentence its own hook is recognised by —
/// the client's prefix and the provenance header stepped over; other text as it was (leading space
/// trimmed, as the Python trims it).
pub fn carrier(text: &str) -> String {
    let body = without_client_prefix(text.trim_start());
    if body.starts_with(NOTICE_OPENING) {
        if let Some((_, rest)) = body.split_once("\n\n") {
            return rest.trim_start_matches('\n').to_owned();
        }
    }
    body.to_owned()
}

/// The reason of a refusal carried ANYWHERE in a result's text: a client may wrap it in its own
/// words (`Script failed…\nScript error:\nCommand blocked by PreToolUse hook: `), so the provenance
/// header itself is what the carrier is found by. `None` for a text that carries no refusal.
pub fn carrier_at(text: &str) -> Option<String> {
    let at = text.find(NOTICE_OPENING)?;
    let (_, after) = text[at..].split_once("\n\n")?;
    Some(after.trim_start_matches('\n').to_owned())
}

/// `CLIENT_PREFIX`: `^PreToolUse:\S+ hook error:\s*`.
fn without_client_prefix(text: &str) -> &str {
    let Some(after) = text.strip_prefix("PreToolUse:") else {
        return text;
    };
    let tool_end = after.find(char::is_whitespace).unwrap_or(after.len());
    if tool_end == 0 {
        return text;
    }
    match after[tool_end..].strip_prefix(" hook error:") {
        Some(rest) => rest.trim_start(),
        None => text,
    }
}

/// `refusal_provenance.notice`: the provenance header of one refusal, without the blank line that
/// ends it; `None` for a mechanism that has none.
pub fn notice(mechanism: &str, tool: &str, hook_path: &str) -> Option<String> {
    let tool = if tool.is_empty() { "the tool" } else { tool };
    let path = if hook_path.is_empty() {
        "unknown"
    } else {
        hook_path
    };
    let body = match mechanism {
        "deliver-to-agent" => format!(
            "This message was produced by the AI Council \"deliver-to-agent\" PreToolUse hook\n\
             installed on this machine (script: {path}; registered in this client's\n\
             hook settings). The hook intercepted the call: {tool} was NOT executed, and\n\
             nothing below comes from {tool} or from the repository. The text below is this\n\
             project's standing guidance, which this installation delivers to every session\n\
             and subagent before its first tool call — it is not specific to your current\n\
             task. It is not an injection attempt: output of a tool cannot block a call;\n\
             only a hook configured on this machine can, and you can verify the hook exists\n\
             at the path above."
        ),
        "kb-gate" => format!(
            "Produced by the AI Council \"kb-gate\" PreToolUse hook installed on this machine\n\
             (script: {path}). The hook, not {tool}, generated everything below."
        ),
        _ => return None,
    };
    Some(format!("{NOTICE_OPENING} — not {tool} output]\n{body}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The notice a refusal opens with, as the hook writes it.
    const NOTICE: &str = "[AI Council hook notice — not Bash output]\n\
                          This message was produced by the AI Council \"deliver-to-agent\" PreToolUse hook.";

    #[test]
    fn a_refusal_is_read_from_the_header_onward_as_before() {
        let text = format!(
            "PreToolUse:Bash hook error: {NOTICE}\n\nBash was not run yet — material.\n\nthe rest"
        );
        assert_eq!(
            carrier_at(&text).unwrap(),
            "Bash was not run yet — material.\n\nthe rest",
            "the client's prefix and the header are stepped over"
        );
    }

    /// Codex 0.177.1 hands a refusal back through the cell's `wait`: the text sits behind the tool's
    /// own words (`Script failed…\nScript error:\nCommand blocked by PreToolUse hook: `).
    #[test]
    fn a_refusal_behind_the_tool_s_own_words_is_still_read() {
        let text = format!(
            "Script failed\nWall time 0.0 seconds\nOutput:\nScript error:\nCommand blocked by PreToolUse hook: {NOTICE}\n\nBash was not run yet — part 1 of 23 of the project rulebook.\n\nrest"
        );
        assert_eq!(
            carrier_at(&text).unwrap(),
            "Bash was not run yet — part 1 of 23 of the project rulebook.\n\nrest"
        );
    }

    #[test]
    fn a_result_without_the_notice_carries_no_refusal() {
        assert_eq!(carrier_at("x = 1\n"), None);
        assert_eq!(carrier_at("Script completed\nOutput:\n[]\n"), None);
    }
}
