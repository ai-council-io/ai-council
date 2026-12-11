//! Whether this Claude Code can run a hook without a shell (`command` + `args`), the form every hook
//! on the program is registered in (HK-D7): from the registry's `min_version` of claude-code. One it
//! cannot ask is named and left to run — Claude Code found by its folder alone still gets Council
//! (HK-D10).

use std::process::{Command, Stdio};

use serde_json::Value;

use super::AGENT;
use crate::agents::TABLE;
use crate::agents_here::on_path;
use crate::env::Env;

/// The words that tell the person this Claude Code is too old, or None when it is not (or could not
/// be asked, which is said on stderr).
pub fn too_old(env: &Env) -> Option<String> {
    let minimum = minimum();
    let Some(claude) = on_path("claude", env, std::env::consts::OS) else {
        eprintln!("[warn] claude is not on PATH: the Claude Code version was not checked; Council's hooks on the");
        eprintln!("       program need Claude Code {minimum} or newer.");
        return None;
    };
    let answer = Command::new(claude)
        .arg("--version")
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .map(|out| {
            String::from_utf8_lossy(&out.stdout)
                .trim_end_matches('\n')
                .to_owned()
        })
        .unwrap_or_default();
    let version = answer.split(' ').next().unwrap_or_default();
    if !looks_like_a_version(version) {
        eprintln!("[warn] 'claude --version' answered '{answer}': the Claude Code version was not checked.");
        return None;
    }
    before(version, &minimum).then(|| {
        format!(
            "Claude Code {version} is older than {minimum}, the first that runs a hook without a shell: \
             update Claude Code (claude update) and run this installer again"
        )
    })
}

fn minimum() -> String {
    let registry: Value = serde_json::from_str(TABLE).unwrap_or_default();
    registry["agents"]
        .as_array()
        .and_then(|all| all.iter().find(|agent| agent["id"] == AGENT))
        .and_then(|agent| agent["min_version"].as_str())
        .unwrap_or_default()
        .to_owned()
}

/// A digit first, then a dot followed by a digit somewhere — the shape `[0-9]*.[0-9]*` the bash
/// installer accepted.
fn looks_like_a_version(text: &str) -> bool {
    let bytes = text.as_bytes();
    bytes.first().is_some_and(u8::is_ascii_digit)
        && bytes
            .windows(2)
            .skip(1)
            .any(|pair| pair[0] == b'.' && pair[1].is_ascii_digit())
}

/// Whether the dotted version `a` is older than `b`, compared number by number over the first three;
/// a part's leading digits are its number, a missing part is 0.
fn before(a: &str, b: &str) -> bool {
    let parts = |text: &str| -> [u64; 3] {
        let mut out = [0; 3];
        for (slot, part) in out.iter_mut().zip(text.split('.')) {
            let digits: String = part.chars().take_while(char::is_ascii_digit).collect();
            *slot = digits.parse().unwrap_or(0);
        }
        out
    };
    parts(a) < parts(b)
}

#[cfg(test)]
mod tests {
    use super::{before, looks_like_a_version};

    #[test]
    fn versions_compare_number_by_number() {
        assert!(before("2.1.100", "2.1.139"));
        assert!(before("2.0.999", "2.1.0"));
        assert!(!before("2.1.139", "2.1.139"));
        assert!(!before("2.10.0", "2.9.9"));
        assert!(before("2", "2.0.1"));
    }

    #[test]
    fn only_a_version_shaped_answer_is_read() {
        assert!(looks_like_a_version("2.1.332"));
        assert!(!looks_like_a_version("unexpected"));
        assert!(!looks_like_a_version("2"));
        assert!(!looks_like_a_version(".2"));
    }
}
