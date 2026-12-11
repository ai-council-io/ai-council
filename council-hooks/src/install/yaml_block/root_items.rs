//! Council's own entry of a YAML file whose top level is a list — DeepSeek Harness's loader patch
//! (`cordis.patch.yml`) —: the entry `- insert:` whose list holds one row, `- id: <id>`, set or taken
//! out line by line, every other entry as the person left it. A file with nothing in it, or only
//! `[]`, is an empty list; taking Council's entry out of a list it was the last of leaves `[]`, so the
//! file still reads as a list.
//!
//! Refused with the reason, the file left alone: a tab in an indentation, several documents, a top
//! level that is not a list in block style, Council's row standing in an entry with other rows, and
//! Council's entry twice. An entry of the person's own that names the row by its id — an override
//! (`- id: <id>` with `disabled: true`) — is theirs, and stays.

use super::{content, indent, lines_of, without_ending, Refused};

const EMPTY: &str = "[]";

struct Entries {
    lines: Vec<String>,
    /// Council's entry, (first line, line after its block).
    ours: Option<(usize, usize)>,
    /// The line holding `[]`, when that is the whole list.
    empty: Option<usize>,
}

/// The value of a `- id:` row line, its quotes taken off.
fn row_id(line: &str) -> Option<&str> {
    let line = line.split(" #").next().unwrap_or_default().trim();
    let value = line.strip_prefix("- id:")?.trim();
    Some(value.trim_matches(['"', '\'']))
}

fn entries(text: &str, id: &str) -> Refused<Entries> {
    let lines = lines_of(text)?;
    let top: Vec<usize> = (0..lines.len())
        .filter(|&i| content(&lines[i]) && indent(&lines[i]) == 0)
        .collect();
    let empty = match top.as_slice() {
        [only] if without_ending(&lines[*only]).trim() == EMPTY => Some(*only),
        _ => None,
    };
    if empty.is_none() {
        if let Some(&odd) = top.iter().find(|&&i| !is_item(&lines[i])) {
            let what = if lines[odd].trim_start().starts_with('[') {
                "the top-level list is written in flow style"
            } else {
                "the top level is not a list"
            };
            return Err(what.to_owned());
        }
    }
    let ours = ours(&lines, &top, id)?;
    Ok(Entries { lines, ours, empty })
}

fn is_item(line: &str) -> bool {
    let line = without_ending(line);
    line == "-" || line.starts_with("- ")
}

/// Council's entry among the top-level entries starting at `top`: `- insert:` over the one row `id`.
fn ours(lines: &[String], top: &[usize], id: &str) -> Refused<Option<(usize, usize)>> {
    let mut found = None;
    for (n, &start) in top.iter().enumerate() {
        let mut stop = top.get(n + 1).copied().unwrap_or(lines.len());
        while stop > start + 1 && !content(&lines[stop - 1]) {
            stop -= 1;
        }
        let rows: Vec<&str> = lines[start + 1..stop]
            .iter()
            .filter_map(|line| row_id(line))
            .collect();
        if !rows.contains(&id) {
            continue;
        }
        if without_ending(&lines[start]).trim_end() != "- insert:" || rows.len() != 1 {
            return Err(format!(
                "the row {id} stands in an entry of yours with other rows"
            ));
        }
        if found.replace((start, stop)).is_some() {
            return Err(format!("Council's entry for {id} is there twice"));
        }
    }
    Ok(found)
}

/// The text with no content line left, read as the empty list `[]`, and the same text otherwise.
fn as_list(text: String) -> String {
    let lines = super::split_lines(&text);
    if lines.iter().any(|line| content(line)) {
        return text;
    }
    let mut text = text;
    if !text.is_empty() && !text.ends_with('\n') {
        text.push('\n');
    }
    text + EMPTY + "\n"
}

/// `text` with Council's entry for `id` set to `entry` — whole lines, `- insert:` first — in its
/// place, or after the last entry; refused when taking it out again would not give back the file
/// without it.
pub fn put_root_item(text: &str, id: &str, entry: &[String]) -> Refused<String> {
    let found = entries(text, id)?;
    let mut lines = found.lines.clone();
    let block: Vec<String> = entry.iter().map(|line| format!("{line}\n")).collect();
    match (found.ours, found.empty) {
        (Some((start, stop)), _) => drop(lines.splice(start..stop, block)),
        (None, Some(at)) => drop(lines.splice(at..=at, block)),
        (None, None) => {
            if let Some(last) = lines.last_mut().filter(|last| !last.ends_with('\n')) {
                last.push('\n');
            }
            lines.extend(block);
        }
    }
    let after = lines.concat();
    let base = as_list(drop_root_item(text, id)?);
    let again = as_list(drop_root_item(&after, id)?);
    if again != base && again != format!("{base}\n") {
        return Err(
            "taking the entry out again would not give the file back; it was not changed"
                .to_owned(),
        );
    }
    Ok(after)
}

/// `text` without Council's entry for `id`; a list it was the last of is left as `[]`.
pub fn drop_root_item(text: &str, id: &str) -> Refused<String> {
    let found = entries(text, id)?;
    let Some((start, stop)) = found.ours else {
        return Ok(text.to_owned());
    };
    let mut lines = found.lines;
    lines.drain(start..stop);
    Ok(as_list(lines.concat()))
}

/// The lines of Council's entry for `id`, without their endings, or `None`.
pub fn root_item_lines(text: &str, id: &str) -> Refused<Option<Vec<String>>> {
    let found = entries(text, id)?;
    Ok(found.ours.map(|(start, stop)| {
        found.lines[start..stop]
            .iter()
            .map(|line| without_ending(line).to_owned())
            .collect()
    }))
}
