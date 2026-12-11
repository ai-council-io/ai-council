//! What a hook asks mcp-server to render of the project's rules for one channel
//! (`POST /mcp/hooks/project-rules`, HK-1.2) and how it keeps the answer — `_hook_rules_body` and
//! `_hook_rules_answer` of `common.sh`, in their formats: the rotation cursor, the versions record and
//! the text a bash hook beside the program reads are the ones this writes.
//!
//! The request carries what only this machine knows (HK-D2): the channel the person's limit holds
//! the render to (`rules_per_prompt`, `rulebook_at_start`), the session's count, the rotation's cursor
//! and the reader's window and held records (`fqn<TAB>version`). The person's limits are applied by
//! the server; what the answer says about them is `render::delivery_facts`.
//!
//! What it does not do: send anything; record the versions in the reader's window — that is
//! `rulebook::commit_versions`, after the text reached the reader; read a version the server sent as
//! something other than a string or a number the way jq's `\(.)` would print it — the server sends
//! integers; refuse a version row of one item, which jq reads as `<fqn>\tnull` and the bash hook's
//! interpreter road refuses — the program takes jq's reading.

use std::fs;
use std::path::Path;

use serde_json::{json, Map, Value};

use crate::render;

/// What the body says beside the records.
pub struct Ask<'a> {
    pub project: &'a str,
    pub budget: u64,
    /// `rules_per_prompt` or `rulebook_at_start`.
    pub channel: &'a str,
    pub spent: u64,
    pub limits_max_age: Option<u64>,
    /// The rotation's cursor file: present makes the render a turn of the rotation, even when the
    /// file is not there yet.
    pub cursor: Option<&'a Path>,
    /// The reader's window record — sent only when the file exists.
    pub window: Option<&'a Path>,
    pub held: Option<&'a Path>,
}

/// `_hook_rules_body`.
pub fn body(ask: &Ask) -> Value {
    let mut body = json!({
        "project": ask.project, "budget_chars": ask.budget, "channel": ask.channel,
        "spent_chars": ask.spent, "held": record(ask.held),
    });
    if let Some(age) = ask.limits_max_age {
        body["limits_max_age_s"] = json!(age);
    }
    if let Some(window) = ask.window.filter(|w| w.is_file()) {
        body["window"] = Value::Object(record(Some(window)));
    }
    if let Some(cursor) = ask.cursor {
        let text = fs::read_to_string(cursor).unwrap_or_default();
        body["cursor"] = json!(text.split('\n').next().unwrap_or(""));
    }
    body
}

/// A `fqn<TAB>version` file as an object: rows of two fields or more with a name, the last row for a
/// name winning; nothing for a file that is not there.
fn record(path: Option<&Path>) -> Map<String, Value> {
    let text = path
        .and_then(|p| fs::read_to_string(p).ok())
        .unwrap_or_default();
    let mut rows = Map::new();
    for line in text.split('\n') {
        let mut fields = line.split('\t');
        let (Some(fqn), Some(version)) = (fields.next(), fields.next()) else {
            continue;
        };
        if !fqn.is_empty() {
            rows.insert(fqn.to_owned(), json!(version));
        }
    }
    rows
}

/// The answer as the hook keeps it.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Rendered {
    /// The text with its line's end; empty: nothing to say.
    pub text: String,
    /// `fqn<TAB>version` rows, when the answer has versions to record.
    pub versions: Option<String>,
    /// Where the rotation goes next, when it moved.
    pub next_cursor: Option<String>,
}

/// `_hook_rules_answer`'s verdict: `None` for an answer that is not a render. `with_versions`: the
/// caller records the versions — only then are their rows read, and a row that is not a list makes
/// the answer not a render, as it fails jq's reading of it in bash.
pub fn read_answer(answer: &Value, with_versions: bool) -> Option<Rendered> {
    let text = answer.get("text")?.as_str()?;
    let versions = match answer.get("versions") {
        None | Some(Value::Null) => None,
        Some(Value::Array(rows)) if with_versions => Some(version_rows(rows)?),
        Some(Value::Array(_)) => None,
        Some(_) => return None,
    };
    let next_cursor = match answer.get("next_cursor") {
        None | Some(Value::Null) => None,
        Some(Value::String(next)) => Some(next.clone()),
        Some(_) => return None,
    };
    let text = if text.is_empty() {
        String::new()
    } else {
        format!("{text}\n")
    };
    Some(Rendered {
        text,
        versions,
        next_cursor,
    })
}

/// `.versions[] | "\(.[0])\t\(.[1])"`: a row that is not a list is not a render, as jq fails on it;
/// a missing half reads `null`, as jq prints it.
fn version_rows(rows: &[Value]) -> Option<String> {
    let mut out = String::new();
    for row in rows {
        let pair = row.as_array()?;
        let half = |i: usize| render::interpolated(pair.get(i).unwrap_or(&Value::Null));
        out.push_str(&format!("{}\t{}\n", half(0), half(1)));
    }
    Some(out)
}

/// Where the caller keeps the answer: the text always, the versions and the cursor only where the
/// caller named a file for them.
pub struct Keep<'a> {
    pub text: &'a Path,
    pub versions: Option<&'a Path>,
    pub cursor: Option<&'a Path>,
}

/// The answer written whole into its files.
pub fn lay_out(into: &Keep, rendered: &Rendered) -> std::io::Result<()> {
    fs::write(into.text, &rendered.text)?;
    if let (Some(path), Some(rows)) = (into.versions, &rendered.versions) {
        fs::write(path, rows)?;
    }
    if let (Some(path), Some(next)) = (into.cursor, &rendered.next_cursor) {
        fs::write(path, next)?;
    }
    Ok(())
}
