//! Whether a question the agent asked the knowledge base names a place of the project
//! (`super::kb_gate`, step 4). The question is the INPUT of the agent's own knowledge call, as its
//! dialect reads it (`transcript::Form::kb_inputs`); nothing else the record says about that call —
//! the shell's directory, the branch, ids — is a question.
//!
//! A text of the input names a place when it holds it as the START of a path: at the text's start,
//! after a character no name or path holds, after `./`, or after the project's own root
//! (`<root>/scripts/x`); and the place ends there, at `/` or `\`, or before a character no name
//! holds. So `scripts/run-tests.sh` names `scripts` and not `tests`, and `services/graph-service`
//! names `services/graph-service` and not a root folder `graph-service`.
//!
//! What it does not do: read a relative path in the input from where the shell stood when it was
//! asked — the input does not say, so `tests/x` asked from `engine/` names the root's `tests`; take
//! a root written with `\` off a Windows path; count a place followed by a full stop ("about
//! scripts.") — that question opens nothing, and the gate refuses until it is asked again.

use serde_json::Value;

/// Whether `input` names `place` (a path from the project's root at `root`).
pub(super) fn names(input: &Value, place: &str, root: &str) -> bool {
    match input {
        Value::String(text) => text_names(text, place, root),
        Value::Array(items) => items.iter().any(|item| names(item, place, root)),
        Value::Object(fields) => fields.values().any(|value| names(value, place, root)),
        _ => false,
    }
}

fn text_names(text: &str, place: &str, root: &str) -> bool {
    let root = root.trim_end_matches('/');
    let text = if root.is_empty() {
        text.to_owned()
    } else {
        text.replace(&format!("{root}/"), " ")
    };
    let (text, place) = (text.as_bytes(), place.as_bytes());
    !place.is_empty()
        && (0..text.len()).any(|at| {
            text[at..].starts_with(place) && starts(text, at) && ends(text, at + place.len())
        })
}

fn is_name(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-' | b'.')
}

fn is_separator(byte: u8) -> bool {
    matches!(byte, b'/' | b'\\')
}

fn starts(text: &[u8], at: usize) -> bool {
    match at.checked_sub(1).map(|before| text[before]) {
        None => true,
        Some(b'/') if at >= 2 && text[at - 2] == b'.' => starts(text, at - 2),
        Some(byte) => !is_name(byte) && !is_separator(byte),
    }
}

fn ends(text: &[u8], end: usize) -> bool {
    text.get(end).is_none_or(|&byte| !is_name(byte))
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::names;

    const ROOT: &str = "/work/proj";

    fn says(text: &str, place: &str) -> bool {
        names(&json!({ "target": text }), place, ROOT)
    }

    #[test]
    fn a_place_is_named_at_the_start_of_a_path() {
        assert!(says("scripts/run-tests.sh", "scripts"));
        assert!(says("scripts", "scripts"));
        assert!(says("./scripts/x", "scripts"));
        assert!(says("how does scripts/x work", "scripts"));
        assert!(says("«scripts»", "scripts"));
        assert!(says("services/graph-service/src", "services/graph-service"));
        assert!(says("/work/proj/scripts/x", "scripts"));
        assert!(!says("/work/proj/", ""));
    }

    #[test]
    fn a_place_inside_another_name_or_deeper_in_a_path_is_not_named() {
        assert!(!says("scripts/run-tests.sh", "tests"));
        assert!(!says("services/graph-service", "graph-service"));
        assert!(!says("engine/tests/x", "tests"));
        assert!(!says("../tests/x", "tests"));
        assert!(!says("/elsewhere/tests/x", "tests"));
        assert!(!says("testsuite", "tests"));
        assert!(!says("tests.rs", "tests"));
    }

    #[test]
    fn every_text_of_the_input_is_read_and_nothing_but_text() {
        let input = json!({ "project": "p", "paths": ["a/x", { "deep": "scripts/y" }], "n": 7 });
        assert!(names(&input, "scripts", ROOT));
        assert!(!names(&json!({ "scripts": 1 }), "scripts", ROOT));
        assert!(names(&json!("scripts"), "scripts", ""));
    }
}
