//! What recall counts: the identifiers in an agent's OWN words, one key per subject, with the
//! shapes of the work left out — the engine of `recall-trigger.sh` (bash@e51b74dd, its embedded
//! Python), ported rule for rule (HK-3.2). Why each rule is what it is, and the blind spots the
//! counter keeps on purpose, are in that script's header and in
//! `knowledge/changelog/f05e9075fc144fa7858a961a9fd1489d`.
//!
//! What it does not do: read a transcript, keep a tally or ask the base — `recall_state` and the
//! hook do. And it is not a regex engine: `identifiers` reproduces `IDENT.finditer` for that one
//! pattern by its structure (a match starts where a Unicode `\w` run starts; every branch but the
//! tag and kebab must cover that run whole), which `regex-lite` cannot express — no lookahead, an
//! ASCII-only `\b`.

use serde_json::Value;

/// The decision-tag families, named once: they feed what counts as a tag and what is exempt from
/// the length floor.
pub const TAG_FAMILIES: [&str; 4] = ["ADR", "AM", "AF", "T"];
const KEBAB_MIN_LEN: usize = 7;
const KEBAB_MAX_PARTS: usize = 4;

/// Hyphenated English an agent writes while reasoning.
const KEBAB_PROSE: &[&str] = &[
    "read-only",
    "fail-open",
    "fail-closed",
    "end-to-end",
    "cross-session",
    "per-session",
    "kebab-case",
    "snake-case",
    "camel-case",
    "up-to-date",
    "non-empty",
    "so-called",
    "well-known",
    "one-liner",
    "first-parent",
    "no-op",
    "mid-turn",
    "one-shot",
    "two-pass",
    "host-side",
    "server-side",
    "client-side",
    "in-place",
    "ai-council",
    "claude-code",
];

/// Terms that say nothing about WHAT the agent is thinking about: its instruments, query and
/// envelope furniture, the client's vocabulary, platforms, gRPC status names.
const STOPWORDS: &[&str] = &[
    "brief_me_on",
    "get_knowledge",
    "store_knowledge",
    "list_knowledge",
    "list_conventions",
    "create_convention",
    "delete_convention",
    "search_code",
    "update_knowledge",
    "delete_knowledge",
    "merge_knowledge",
    "ask_question",
    "explore_entity",
    "find_usages",
    "start_analysis",
    "grep_code",
    "tointeger",
    "tofloat",
    "tostring",
    "coalesce",
    "file_path",
    "project_id",
    "session_id",
    "tool_name",
    "tool_input",
    "affected_patterns",
    "updated_at",
    "created_at",
    "deleted_at",
    "content_hash",
    "ai_council",
    "knowledge_entry",
    "os_path",
    "sys_argv",
    "json_dumps",
    "json_loads",
    "pretooluse",
    "posttooluse",
    "userpromptsubmit",
    "sessionstart",
    "sessionend",
    "precompact",
    "multiedit",
    "toolsearch",
    "listagents",
    "notebookedit",
    "webfetch",
    "websearch",
    "exitplanmode",
    "enterplanmode",
    "todowrite",
    "askuserquestion",
    "sendmessage",
    "bashoutput",
    "claudecode",
    "github",
    "gitlab",
    "sonarqube",
    "typescript",
    "javascript",
    "elevenlabs",
    "speechkit",
    "postgresql",
    "openspec",
    "invalid_argument",
    "not_found",
    "permission_denied",
    "failed_precondition",
    "already_exists",
    "deadline_exceeded",
    "resource_exhausted",
    "data_loss",
];

/// Python's `\w` on a `str`: a letter or digit of any script, or `_`.
fn is_word(c: char) -> bool {
    c == '_' || c.is_alphanumeric()
}

/// Every identifier in `text`, left to right, as `IDENT.finditer` yields them.
pub fn identifiers(text: &str) -> Vec<&str> {
    let chars: Vec<(usize, char)> = text.char_indices().collect();
    let byte = |i: usize| chars.get(i).map_or(text.len(), |c| c.0);
    let mut found = Vec::new();
    let mut i = 0;
    while i < chars.len() {
        let starts = is_word(chars[i].1) && (i == 0 || !is_word(chars[i - 1].1));
        if let Some(end) = starts.then(|| match_at(&chars, i)).flatten() {
            found.push(&text[byte(i)..byte(end)]);
            i = end;
        } else {
            i += 1;
        }
    }
    found
}

/// The end of the run of word characters starting at `i`.
fn run_end(chars: &[(usize, char)], i: usize) -> usize {
    (i..chars.len())
        .find(|&j| !is_word(chars[j].1))
        .unwrap_or(chars.len())
}

fn run_text(chars: &[(usize, char)], from: usize, to: usize) -> String {
    chars[from..to].iter().map(|c| c.1).collect()
}

/// `IDENT`'s branches in its order at a run's start: the end of the first that matches.
fn match_at(chars: &[(usize, char)], i: usize) -> Option<usize> {
    if let Some(end) = tag_at(chars, i) {
        return Some(end);
    }
    let end = run_end(chars, i);
    let run = run_text(chars, i, end);
    if is_screaming_snake(&run) || is_snake(&run) || is_camel(&run) || is_pascal(&run) {
        return Some(end);
    }
    kebab_at(chars, i)
}

/// `(ADR|AM|AF|T)-\d+(\.\d+)*`: a family, a run of digits, and more `.digits` while they hold.
fn tag_at(chars: &[(usize, char)], i: usize) -> Option<usize> {
    let end = run_end(chars, i);
    if !TAG_FAMILIES.contains(&run_text(chars, i, end).as_str()) {
        return None;
    }
    let mut end = digits_after(chars, end, '-')?;
    while let Some(next) = digits_after(chars, end, '.') {
        end = next;
    }
    Some(end)
}

/// After `sep` at `at`, a whole word run of ASCII digits: where it ends.
fn digits_after(chars: &[(usize, char)], at: usize, sep: char) -> Option<usize> {
    if chars.get(at).map(|c| c.1) != Some(sep) || !chars.get(at + 1).is_some_and(|c| is_word(c.1)) {
        return None;
    }
    let end = run_end(chars, at + 1);
    chars[at + 1..end]
        .iter()
        .all(|c| c.1.is_ascii_digit())
        .then_some(end)
}

/// `[a-z][a-z0-9]*(-[a-z0-9]+)+`: whole word runs joined by single hyphens, as many as hold.
fn kebab_at(chars: &[(usize, char)], i: usize) -> Option<usize> {
    let lower_alnum = |from: usize, to: usize| {
        chars[from..to]
            .iter()
            .all(|c| c.1.is_ascii_lowercase() || c.1.is_ascii_digit())
    };
    let mut end = run_end(chars, i);
    if !chars[i].1.is_ascii_lowercase() || !lower_alnum(i, end) {
        return None;
    }
    let mut parts = 1;
    while chars.get(end).map(|c| c.1) == Some('-')
        && chars.get(end + 1).is_some_and(|c| is_word(c.1))
    {
        let next = run_end(chars, end + 1);
        if !lower_alnum(end + 1, next) {
            break;
        }
        end = next;
        parts += 1;
    }
    (parts > 1).then_some(end)
}

/// Parts split on `_`, at least two, none empty, each of `allowed`, the first starting with `first`.
fn underscored(run: &str, first: fn(char) -> bool, allowed: fn(char) -> bool) -> bool {
    let parts: Vec<&str> = run.split('_').collect();
    parts.len() > 1
        && parts
            .iter()
            .all(|p| !p.is_empty() && p.chars().all(allowed))
        && run.chars().next().is_some_and(first)
}

/// `[A-Z][A-Z0-9]*(_[A-Z0-9]+)+`
fn is_screaming_snake(run: &str) -> bool {
    underscored(
        run,
        |c| c.is_ascii_uppercase(),
        |c| c.is_ascii_uppercase() || c.is_ascii_digit(),
    )
}

/// `[a-z][a-z0-9]*(_[a-z0-9]+)+`
fn is_snake(run: &str) -> bool {
    underscored(
        run,
        |c| c.is_ascii_lowercase(),
        |c| c.is_ascii_lowercase() || c.is_ascii_digit(),
    )
}

/// `[a-z]+([A-Z]+[a-z0-9]*)+`: lowercase letters, then a capital, then any ASCII alphanumerics.
fn is_camel(run: &str) -> bool {
    let Some(capital) = run.find(|c: char| c.is_ascii_uppercase()) else {
        return false;
    };
    capital > 0
        && run[..capital].chars().all(|c| c.is_ascii_lowercase())
        && run.chars().all(|c| c.is_ascii_alphanumeric())
}

/// `(?=[A-Za-z0-9]*[a-z])([A-Z]+[a-z0-9]*){2,}`: a capital first, two capitals at least (a run
/// of them can be split into parts), and a lowercase letter somewhere.
fn is_pascal(run: &str) -> bool {
    run.chars().next().is_some_and(|c| c.is_ascii_uppercase())
        && run.chars().all(|c| c.is_ascii_alphanumeric())
        && run.chars().filter(char::is_ascii_uppercase).count() >= 2
        && run.chars().any(|c| c.is_ascii_lowercase())
}

/// `^(adr|am|af|t)-\d+`'s family and digits on a lowercased token.
fn tag_prefix(token: &str) -> Option<(&str, &str)> {
    let (family, rest) = token.split_once('-')?;
    if !TAG_FAMILIES.iter().any(|f| f.eq_ignore_ascii_case(family)) {
        return None;
    }
    let digits = &rest[..rest
        .find(|c: char| !c.is_ascii_digit())
        .unwrap_or(rest.len())];
    (!digits.is_empty()).then_some((family, digits))
}

/// One key per subject: lower case, and a tag folded to its phase (`AM-6.1` and `AM-6.2` → `am-6`).
pub fn normalise(token: &str) -> String {
    let lower = token.to_lowercase();
    match tag_prefix(&lower) {
        Some((family, digits)) => format!("{family}-{digits}"),
        None => lower,
    }
}

/// `^(adr|am|af|t)-\d+$` on a key.
fn is_tag(key: &str) -> bool {
    tag_prefix(key).is_some_and(|(family, digits)| key.len() == family.len() + 1 + digits.len())
}

fn is_furniture(key: &str) -> bool {
    STOPWORDS.contains(&key)
        || ["_service", "-service", "_server", "-server"]
            .iter()
            .any(|end| key.ends_with(end))
}

fn is_prose_compound(key: &str) -> bool {
    key.contains('-')
        && !is_tag(key)
        && (KEBAB_PROSE.contains(&key)
            || key.len() < KEBAB_MIN_LEN
            || key.matches('-').count() >= KEBAB_MAX_PARTS)
}

/// `^[A-Z]{2,}s$` — `UUIDs`, `TODOs`: judged on the token, before it is folded.
fn is_plural_acronym(token: &str) -> bool {
    token.len() >= 3
        && token.ends_with('s')
        && token[..token.len() - 1]
            .chars()
            .all(|c| c.is_ascii_uppercase())
}

fn too_short(key: &str) -> bool {
    key.len() < 5 && !is_tag(key)
}

/// The segments of the working branch's name: an address the agent repeats, never a subject.
pub fn branch_words(branch: &str) -> Vec<String> {
    let lower = branch.to_lowercase().replace('/', " ");
    let mut words = Vec::new();
    for chunk in lower.split_whitespace() {
        let parts = std::iter::once(chunk)
            .chain(chunk.split('-'))
            .chain(chunk.split('_'));
        words.extend(parts.filter(|p| p.chars().count() > 2).map(str::to_owned));
    }
    words
}

/// The key `token` counts under, or `None` when it is the shape of the work rather than a subject.
pub fn key_of(token: &str, branch: &[String]) -> Option<String> {
    if is_plural_acronym(token) {
        return None;
    }
    let key = normalise(token);
    let skipped =
        is_furniture(&key) || too_short(&key) || is_prose_compound(&key) || branch.contains(&key);
    (!skipped).then_some(key)
}

/// What the ASSISTANT itself wrote in a Claude Code record: its `text` and `thinking` blocks, joined
/// by a space — `""` for any other record. A record with two empty blocks is `" "`, an own turn, as in
/// the engine. Claude Code's `transcript::Form::own_words`; other agents' records have their own.
pub fn own_words(record: &Value) -> String {
    if record.get("type").and_then(Value::as_str) != Some("assistant") {
        return String::new();
    }
    let Some(content) = record.pointer("/message/content").and_then(Value::as_array) else {
        return String::new();
    };
    let blocks = content.iter().filter(|block| {
        matches!(
            block.get("type").and_then(Value::as_str),
            Some("text" | "thinking")
        )
    });
    blocks
        .map(|block| {
            truthy_text(block.get("text"))
                .or_else(|| truthy_text(block.get("thinking")))
                .unwrap_or_default()
        })
        .collect::<Vec<_>>()
        .join(" ")
}

/// A field's text when Python would find it truthy, as `str()` spells the common shapes.
fn truthy_text(value: Option<&Value>) -> Option<String> {
    match value? {
        Value::String(text) if !text.is_empty() => Some(text.clone()),
        Value::Number(n) if n.as_f64() != Some(0.0) => Some(n.to_string()),
        Value::Bool(true) => Some("True".to_owned()),
        _ => None,
    }
}

const KNOWN_KINDS: [&str; 5] = ["decision", "note", "changelog", "diagram", "procedure"];

/// Every knowledge address in `line`: `knowledge/<kind>/<id>`, `KNOWN_FQN.finditer`'s matches.
pub fn known_fqns(line: &str) -> Vec<&str> {
    let mut found = Vec::new();
    let mut from = 0;
    while let Some(at) = line[from..].find("knowledge/").map(|i| from + i) {
        match fqn_end(line, at) {
            Some(end) => {
                found.push(&line[at..end]);
                from = end;
            }
            None => from = at + 1,
        }
    }
    found
}

/// `knowledge/(kind)/[0-9a-z][0-9a-z-]{5,}` at `at`: where it ends, longest first.
fn fqn_end(line: &str, at: usize) -> Option<usize> {
    let rest = &line[at + "knowledge/".len()..];
    let kind = KNOWN_KINDS
        .iter()
        .find(|k| rest.starts_with(&format!("{k}/")))?;
    let id_at = at + "knowledge/".len() + kind.len() + 1;
    let id = &line[id_at..];
    let length = id
        .find(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-'))
        .unwrap_or(id.len());
    let first_ok = id
        .chars()
        .next()
        .is_some_and(|c| c.is_ascii_lowercase() || c.is_ascii_digit());
    (first_ok && length >= 6).then_some(id_at + length)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_shape_is_one_identifier_and_prose_is_none() {
        // The last two words are Cyrillic ("privet_mir", "fooBar"), written as escapes.
        let text =
            "AM-11.3 then ADR-078-x, MAPS_TO, rag_service, getOIDCToken, OIDCLoginProtocol, \
                    agent-job-worker, CLAUDE, Fixed, IDs, \u{43f}\u{440}\u{438}\u{432}\u{435}\u{442}_\u{43c}\u{438}\u{440}, \
                    foo\u{411}\u{430}\u{440}";
        assert_eq!(
            identifiers(text),
            [
                "AM-11.3",
                "ADR-078",
                "MAPS_TO",
                "rag_service",
                "getOIDCToken",
                "OIDCLoginProtocol",
                "agent-job-worker",
                "IDs"
            ]
        );
    }

    #[test]
    fn a_tag_folds_to_its_phase_and_is_exempt_from_the_floor() {
        assert_eq!(normalise("AM-6.1"), "am-6");
        assert_eq!(key_of("AM-6.1", &[]).as_deref(), Some("am-6"));
        assert_eq!(key_of("IDs", &[]), None);
        assert_eq!(key_of("UUIDs", &[]), None);
        assert_eq!(key_of("GitHub", &[]), None);
        assert_eq!(key_of("graph-service", &[]), None);
        assert_eq!(key_of("one-shot", &[]), None);
        assert_eq!(
            key_of("delivery_reach", &branch_words("feat/delivery-reach")).as_deref(),
            Some("delivery_reach")
        );
        assert_eq!(
            key_of("associative-memory", &branch_words("associative-memory")),
            None
        );
    }

    #[test]
    fn known_addresses_are_found_whole() {
        let line = r#"{"x":"knowledge/note/9f3bb68ce51b44d8 and knowledge/note/abc and knowledge/decision/adr-061-x"}"#;
        assert_eq!(
            known_fqns(line),
            [
                "knowledge/note/9f3bb68ce51b44d8",
                "knowledge/decision/adr-061-x"
            ]
        );
    }
}
