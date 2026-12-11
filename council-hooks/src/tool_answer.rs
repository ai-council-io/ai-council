//! What a Council knowledge tool's answer says, read by the hooks that run after it: which entries it
//! handed over WHOLE (`knowledge-read`) and which file a brief resolved its target to (`kb-marker`).
//!
//! What it does not do:
//! - record an entry it was not handed whole: a `get_knowledge` window (`<body_window`) or a draft
//!   shown in the body's place is a part, and reading every window of a long entry is not holding it
//!   — the entry is then sent again, the repeat direction;
//! - record an entry named by a short fqn (`<knowledge_omitted>` rows) or with no `content_hash`: a key
//!   over the empty version would claim every version, and graph-service matches none;
//! - take a file from any `<brief` tag but the first (the target's own), or a stored path this
//!   checkout does not hold.

use std::collections::HashMap;
use std::path::Path;
use std::sync::OnceLock;

use regex_lite::Regex;
use serde_json::Value;

/// What `get_knowledge` prints when the text in the body's place is not the body.
const PARTIAL: [&str; 2] = ["<body_window", "NOT the entry's own body"];

/// Every string in a tool's answer, a JSON document inside a string included, joined by line breaks.
///
/// Measured on a real payload: Claude Code's `tool_response` is a STRING holding `{"result": "<…>"}`;
/// a client may hand an object or a list of content blocks instead, so every shape is walked.
pub fn text_of(answer: &str) -> String {
    strings(&Value::String(answer.to_owned())).join("\n")
}

fn strings(value: &Value) -> Vec<String> {
    match value {
        Value::String(text) => match serde_json::from_str::<Value>(text) {
            Ok(inner @ (Value::Object(_) | Value::Array(_))) => strings(&inner),
            _ => vec![text.clone()],
        },
        Value::Object(map) => map.values().flat_map(strings).collect(),
        Value::Array(items) => items.iter().flat_map(strings).collect(),
        _ => Vec::new(),
    }
}

fn regex(cell: &'static OnceLock<Regex>, pattern: &str) -> &'static Regex {
    cell.get_or_init(|| Regex::new(pattern).expect("a fixed pattern compiles"))
}

fn attributes(tag: &str) -> HashMap<String, String> {
    static ATTR: OnceLock<Regex> = OnceLock::new();
    regex(&ATTR, r#"([A-Za-z_]+)="([^"]*)""#)
        .captures_iter(tag)
        .map(|c| (c[1].to_owned(), c[2].to_owned()))
        .collect()
}

/// `(fqn, content_hash)` of every entry the tool's answer handed over whole, version named, each fqn
/// once in the order the answer names them.
pub fn whole_reads(tool: &str, text: &str) -> Vec<(String, String)> {
    static ENTRY: OnceLock<Regex> = OnceLock::new();
    static BRIEF_ENTRY: OnceLock<Regex> = OnceLock::new();
    let found: Vec<(HashMap<String, String>, bool)> = match tool {
        "get_knowledge" => regex(
            &ENTRY,
            r"(?s)<knowledge_entry\b([^>]*)>(.*?)</knowledge_entry>",
        )
        .captures_iter(text)
        .map(|c| (attributes(&c[1]), PARTIAL.iter().any(|m| c[2].contains(m))))
        .collect(),
        "brief_me_on" => regex(&BRIEF_ENTRY, r"(?s)<knowledge\b([^>]*)>")
            .captures_iter(text)
            .map(|c| (attributes(&c[1]), false))
            .collect(),
        _ => Vec::new(),
    };
    let mut out: Vec<(String, String)> = Vec::new();
    for (attrs, partial) in found {
        let fqn = attrs.get("fqn").cloned().unwrap_or_default();
        let version = attrs.get("content_hash").cloned().unwrap_or_default();
        let new = !out.iter().any(|(seen, _)| *seen == fqn);
        if fqn.contains("::knowledge/") && !version.is_empty() && !partial && new {
            out.push((fqn, version));
        }
    }
    out
}

/// The `file` of the first `<brief>` tag in `text` — the target's own — unescaped, or "".
pub fn brief_file(text: &str) -> String {
    static BRIEF: OnceLock<Regex> = OnceLock::new();
    static FILE: OnceLock<Regex> = OnceLock::new();
    let Some(head) = regex(&BRIEF, r"<brief\b([^>]*)>").captures(text) else {
        return String::new();
    };
    regex(&FILE, r#"\bfile="([^"]*)""#)
        .captures(&head[1])
        .map_or_else(String::new, |c| unescape(&c[1]))
}

/// `stored` as a path that exists under `project_dir`: as written, else without its first segment
/// (the stored path is `<repo>/<path>` or `<path>`); "" when neither does or it climbs out.
pub fn checkout_path(stored: &str, project_dir: &Path) -> String {
    let clean = stored.trim().trim_start_matches('/');
    let mut candidates = vec![clean];
    if let Some((_, rest)) = clean.split_once('/') {
        candidates.push(rest);
    }
    candidates
        .into_iter()
        .find(|c| !c.is_empty() && !c.split('/').any(|s| s == "..") && project_dir.join(c).exists())
        .unwrap_or_default()
        .to_owned()
}

/// `html.unescape` for what mcp-server escapes in an attribute (`html.escape`): the five entities,
/// and numeric references.
fn unescape(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find('&') {
        out.push_str(&rest[..at]);
        rest = &rest[at..];
        let Some((entity, after)) = entity(rest) else {
            out.push('&');
            rest = &rest[1..];
            continue;
        };
        out.push(entity);
        rest = after;
    }
    out.push_str(rest);
    out
}

fn entity(text: &str) -> Option<(char, &str)> {
    let end = text.find(';')?;
    let name = &text[1..end];
    let named = match name {
        "amp" => Some('&'),
        "lt" => Some('<'),
        "gt" => Some('>'),
        "quot" => Some('"'),
        "apos" => Some('\''),
        _ => None,
    };
    let number = || {
        let digits = name.strip_prefix('#')?;
        let code = match digits.strip_prefix(['x', 'X']) {
            Some(hex) => u32::from_str_radix(hex, 16).ok()?,
            None => digits.parse().ok()?,
        };
        char::from_u32(code)
    };
    Some((named.or_else(number)?, &text[end + 1..]))
}

#[cfg(test)]
mod tests {
    use super::{brief_file, text_of, unescape, whole_reads};

    #[test]
    fn a_string_holding_json_is_walked_and_plain_text_is_kept() {
        assert_eq!(text_of(r#"{"result": "<a>"}"#), "<a>");
        assert_eq!(
            text_of(r#"[{"type":"text","text":"x"},{"text":"y"}]"#),
            "text\nx\ny"
        );
        assert_eq!(text_of("<plain>"), "<plain>");
        assert_eq!(text_of("12"), "12");
    }

    #[test]
    fn a_window_a_short_name_and_a_missing_version_are_not_held() {
        let text = concat!(
            r#"<knowledge_entry fqn="p::knowledge/note/a" content_hash="h1"><content>x</content></knowledge_entry>"#,
            r#"<knowledge_entry fqn="p::knowledge/note/b" content_hash="h2"><body_window from="0"/></knowledge_entry>"#,
            r#"<knowledge_entry fqn="knowledge/note/c" content_hash="h3">x</knowledge_entry>"#,
            r#"<knowledge_entry fqn="p::knowledge/note/d">x</knowledge_entry>"#,
            r#"<knowledge_entry fqn="p::knowledge/note/a" content_hash="h1">again</knowledge_entry>"#,
        );
        let held = whole_reads("get_knowledge", text);
        assert_eq!(held, [("p::knowledge/note/a".to_owned(), "h1".to_owned())]);
        assert!(whole_reads("list_knowledge", text).is_empty());
    }

    #[test]
    fn a_brief_holds_its_knowledge_tags_and_not_its_omitted_rows() {
        let text = concat!(
            r#"<brief target="t" file="ai-council/x/y.py">"#,
            r#"<knowledge type="note" fqn="p::knowledge/note/a" content_hash="h1">body</knowledge>"#,
            r#"<knowledge_omitted fqn="knowledge/note/b" />"#,
        );
        let held = whole_reads("brief_me_on", text);
        assert_eq!(held, [("p::knowledge/note/a".to_owned(), "h1".to_owned())]);
        assert_eq!(brief_file(text), "ai-council/x/y.py");
    }

    #[test]
    fn only_the_first_brief_tag_names_the_place() {
        let text = r#"<brief target="t"><brief file="other.py">"#;
        assert_eq!(brief_file(text), "");
        assert_eq!(unescape("a&amp;b&lt;&#39;&#x41;&bogus;"), "a&b<'A&bogus;");
    }
}
