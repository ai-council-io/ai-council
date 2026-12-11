//! What the context hook asks mcp-server to render about one file (`POST /mcp/hooks/file-context`,
//! HK-1.2) and how it lays the answer out — `hook_held_query`, `_hook_file_context_body`,
//! `_hook_file_context_answer`, `_hook_delivery_facts` and `hook_delivery_spent` of `common.sh`, in
//! their formats: a bash hook beside the program commits, drains and reports what this lays out.
//!
//! The request carries what only this machine knows (HK-D2): the channel's ceilings, the session's
//! count of characters handed over, and the reader's window — each rule's age since its latest
//! delivery and the entries it was shown. What the reader holds WHOLE rides the query as `held`
//! (KC-0.1, `knowledge/decision/c5db3d676ce040d9b75e8b4dd5aa9a60`); the person's window is applied
//! by the server to those ages, not here.
//!
//! What it does not do: send anything; apply a person's limits (the server does); lay the answer out
//! the way the bash hook's interpreter fallback did where it differed from jq — a report with spaces
//! after separators, and a knowledge row whose key is `""` read as keyless; read a limit written as a
//! fraction (`5.0`) the way jq 1.7 does.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

use serde_json::{json, Map, Value};

/// `HELD_MAX_ITEMS` and `REDELIVERY_WINDOW_MAX_MINUTES` of `ai_council_shared.knowledge_redelivery`.
pub const HELD_MAX_ITEMS: usize = 256;
pub const HELD_MAX_MINUTES: i64 = 1440;

/// `hook_held_query WINDOW`: the entries `knowledge-whole` names, newest first, each once, younger
/// than a day, at most `HELD_MAX_ITEMS`, as `<key>.<age in minutes>` joined by `_`.
pub fn held(window: &Path, now: i64) -> String {
    let text = fs::read_to_string(window.join("knowledge-whole")).unwrap_or_default();
    let mut seen = BTreeSet::new();
    let mut out: Vec<String> = Vec::new();
    for line in text.lines().rev() {
        if out.len() >= HELD_MAX_ITEMS {
            break;
        }
        let mut fields = line.split_whitespace();
        let (at, key) = (fields.next().unwrap_or(""), fields.next().unwrap_or(""));
        let hex = key.len() == 16
            && key
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
        if !hex || !at.bytes().all(|b| b.is_ascii_digit()) || seen.contains(key) {
            continue;
        }
        seen.insert(key.to_owned());
        // awk's `int()` truncates toward zero, so a time up to a minute ahead reads as age 0.
        let age = (now - at.parse::<i64>().unwrap_or(0)) / 60;
        if (0..HELD_MAX_MINUTES).contains(&age) {
            out.push(format!("{key}.{age}"));
        }
    }
    out.join("_")
}

/// What the body says beside the reader's window.
pub struct Ask<'a> {
    pub project: &'a str,
    pub place: &'a str,
    pub budget: u64,
    pub inline: Option<u64>,
    pub spent: u64,
    pub limits_max_age: Option<u64>,
    /// The reader's window directory — `None` when the reader could not be named.
    pub window: Option<&'a Path>,
    pub now: i64,
}

/// `_hook_file_context_body`.
pub fn body(ask: &Ask) -> Value {
    let mut body = json!({
        "project": ask.project, "budget_chars": ask.budget, "inline_chars": ask.inline,
        "place": ask.place, "spent_chars": ask.spent,
    });
    if let Some(age) = ask.limits_max_age {
        body["limits_max_age_s"] = json!(age);
    }
    if let Some(window) = ask.window {
        let read = |name: &str| fs::read_to_string(window.join(name)).unwrap_or_default();
        let shown_text = read("knowledge-shown");
        let shown: BTreeSet<&str> = shown_text.split('\n').filter(|l| !l.is_empty()).collect();
        let conventions = ages(&read("conventions-delivered"), ask.now);
        body["window"] = json!({"conventions": conventions, "knowledge": shown});
    }
    body
}

/// Each rule key's seconds since its LATEST delivery; a line that is not `<key> <epoch>` with a
/// positive epoch is skipped.
fn ages(delivered: &str, now: i64) -> Map<String, Value> {
    let mut latest: Vec<(String, i64)> = Vec::new();
    for line in delivered.split('\n') {
        let parts: Vec<&str> = line.split(' ').filter(|p| !p.is_empty()).collect();
        let [key, at] = parts[..] else { continue };
        let Some(at) = count(at).filter(|&at| at > 0) else {
            continue;
        };
        match latest.iter_mut().find(|(k, _)| k == key) {
            Some(entry) => entry.1 = entry.1.max(at),
            None => latest.push((key.to_owned(), at)),
        }
    }
    latest
        .into_iter()
        .map(|(key, at)| (key, json!(now - at)))
        .collect()
}

fn count(text: &str) -> Option<i64> {
    if text.is_empty() || !text.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    text.parse().ok()
}

/// The answer laid out as the hook keeps it — each the whole content of its file in the render
/// directory: `text` with its line's end, `conventions` as `<key> pending` lines, `knowledge` as
/// `<fqn> [<key>]` lines, `receipt` as given, `report` compact.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Rendered {
    pub text: String,
    pub conventions: String,
    pub knowledge: String,
    pub receipt: String,
    pub report: String,
}

impl Rendered {
    /// The text as the hook holds it (`MSG=$(cat text)`): every line end at its end dropped.
    pub fn message(&self) -> &str {
        self.text.trim_end_matches('\n')
    }
}

/// `_hook_file_context_answer`: `None` for an answer that is not a render.
pub fn read_answer(answer: &Value) -> Option<Rendered> {
    let text = answer.get("text")?.as_str()?;
    let keys = answer.get("convention_keys")?.as_array()?;
    let shown = answer.get("knowledge_shown")?.as_array()?;
    let receipt = answer.get("receipt")?.as_str()?;
    let report = match answer.get("report") {
        None | Some(Value::Null) => String::new(),
        Some(report @ Value::Object(_)) => format!("{report}\n"),
        Some(_) => return None,
    };
    Some(Rendered {
        text: if text.is_empty() {
            String::new()
        } else {
            format!("{text}\n")
        },
        conventions: keys
            .iter()
            .map(|k| format!("{} pending\n", interpolated(k)))
            .collect(),
        knowledge: shown
            .iter()
            .map(knowledge_line)
            .collect::<Option<String>>()?,
        receipt: receipt.to_owned(),
        report,
    })
}

/// `if .[1] then "\(.[0]) \(.[1])" else .[0] end`: jq's truth — only `null` and `false` are false. A
/// `null` row reads as `null`; any other row that is not an array makes jq fail, so the answer is
/// not a render.
fn knowledge_line(row: &Value) -> Option<String> {
    match row {
        Value::Null => return Some("null\n".to_owned()),
        Value::Array(_) => {}
        _ => return None,
    }
    let part = |i: usize| row.get(i).map_or_else(|| "null".to_owned(), interpolated);
    let keyed = row
        .get(1)
        .is_some_and(|key| !matches!(key, Value::Null | Value::Bool(false)));
    Some(if keyed {
        format!("{} {}\n", part(0), part(1))
    } else {
        format!("{}\n", part(0))
    })
}

/// jq's `"\(.)"`: a string as it is, anything else as its JSON.
pub(crate) fn interpolated(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

/// The five files in `dir`, written whole.
pub fn lay_out(dir: &Path, rendered: &Rendered) -> std::io::Result<()> {
    let files = BTreeMap::from([
        ("text", &rendered.text),
        ("conventions", &rendered.conventions),
        ("knowledge", &rendered.knowledge),
        ("receipt", &rendered.receipt),
        ("report", &rendered.report),
    ]);
    for (name, content) in files {
        fs::write(dir.join(name), content)?;
    }
    Ok(())
}

/// What the answer says about the person's limits (`HOOK_DELIVERY_*`): an answer without them reads
/// as no limits.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct DeliveryFacts {
    /// The session's total is spent: the render is empty, say so once.
    pub spent: bool,
    /// The person has a limit set: count what is handed over.
    pub counts: bool,
    /// The cap the person's limits put on the rules channel.
    pub limit: Option<u64>,
}

/// `_hook_delivery_facts`.
pub fn delivery_facts(answer: &Value) -> DeliveryFacts {
    DeliveryFacts {
        spent: answer.get("session_spent") == Some(&Value::Bool(true)),
        counts: answer.get("person_has_limits") == Some(&Value::Bool(true)),
        limit: answer.get("person_limit_chars").and_then(whole_number),
    }
}

/// A non-negative JSON integer. jq 1.7 keeps a number's spelling, so the bash hook's jq road reads
/// `5.0` as `5.0` while its interpreter road refuses it; the server sends integers, and the program
/// takes the interpreter's reading.
fn whole_number(value: &Value) -> Option<u64> {
    value.as_u64()
}

/// `hook_delivery_spent`: the characters the hooks handed this session by its own count, 0 for none.
pub fn spent_so_far(session_dir: &Path) -> u64 {
    let text = fs::read_to_string(session_dir.join("delivered-chars")).unwrap_or_default();
    let first = text.split('\n').next().unwrap_or("");
    count(first)
        .and_then(|n| u64::try_from(n).ok())
        .unwrap_or(0)
}
