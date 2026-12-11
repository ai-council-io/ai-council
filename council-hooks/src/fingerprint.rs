//! The line's fingerprint of a whole file — `span_fingerprint` (`ai_council_plugins.ast_fingerprint_stamp`)
//! over every line, as L1 writes `:File.file_fingerprint`: the lines Python's `bytes.splitlines()`
//! yields, those that are not blank, each with its trailing ASCII whitespace taken off, joined by
//! `\n`, SHA-256, the first 32 hex digits. `None` for a file with nothing but blank lines.
//!
//! What it does not do: decode the text — it works on bytes, as the rule does — or read the file;
//! the caller decides what it may read (`tests/fingerprint.rs` holds it to the rule's own answers).

use ring::digest;

const DIGITS: usize = 32;

pub fn of_file(raw: &[u8]) -> Option<String> {
    let kept: Vec<&[u8]> = lines(raw)
        .into_iter()
        .filter(|line| line.iter().any(|byte| !is_space(*byte)))
        .map(rstrip)
        .collect();
    if kept.is_empty() {
        return None;
    }
    let joined = kept.join(&b'\n');
    let hash = digest::digest(&digest::SHA256, &joined);
    let hex: String = hash
        .as_ref()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    Some(hex[..DIGITS].to_owned())
}

/// Python's `bytes.splitlines()`: lines end at `\n`, `\r\n` or `\r`; no empty line after the last end.
fn lines(raw: &[u8]) -> Vec<&[u8]> {
    let mut found = Vec::new();
    let mut start = 0;
    let mut at = 0;
    while at < raw.len() {
        match raw[at] {
            b'\n' => {
                found.push(&raw[start..at]);
                start = at + 1;
            }
            b'\r' => {
                found.push(&raw[start..at]);
                if raw.get(at + 1) == Some(&b'\n') {
                    at += 1;
                }
                start = at + 1;
            }
            _ => {}
        }
        at += 1;
    }
    if start < raw.len() {
        found.push(&raw[start..]);
    }
    found
}

/// The whitespace `bytes.strip()` takes: space, tab, newline, carriage return, vertical tab, form feed.
fn is_space(byte: u8) -> bool {
    matches!(byte, b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c)
}

fn rstrip(line: &[u8]) -> &[u8] {
    let end = line
        .iter()
        .rposition(|byte| !is_space(*byte))
        .map_or(0, |last| last + 1);
    &line[..end]
}
