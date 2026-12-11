//! One child block under a top-level mapping key of a YAML file — goose's `extensions:` —, one item
//! of a top-level list — the retired Aider's `read:`, only taken out (`items.rs`) —, or one item of
//! the list a child holds — Hermes's `hooks.pre_llm_call` (`child_items.rs`) —, or Council's own
//! entry of a file whose top level is a list — DeepSeek Harness's `cordis.patch.yml`
//! (`root_items.rs`) — set or taken out line by line, every other line as the person left it.
//!
//! This reads lines, not YAML: a top-level `<parent>:` line, its children at one indentation, each
//! child's block the lines indented deeper than it. Whatever that reading cannot be sure of is refused
//! with the reason, and the file is left alone: a tab in an indentation, the parent in flow style
//! (`extensions: {}`), several documents (`---`), anchors and aliases under the parent, a parent named
//! twice, a line under the parent indented less than its children, a sequence where children were
//! expected. `put_child` checks itself: taking the child out again must give back the text it was given.
//!
//! What it does not do: read a line ending other than `\n`, `\r\n` or `\r` (Python's `splitlines`, which
//! the port follows, also splits at form feeds and Unicode line separators); `\w` in the anchor test is
//! ASCII, where Python's is Unicode.

mod child_items;
mod items;
mod root_items;

use std::sync::OnceLock;

use regex_lite::Regex;

pub use child_items::{drop_child_item, put_child_item};
pub use items::drop_item;
pub use root_items::{drop_root_item, put_root_item, root_item_lines};

/// A reason the text is not laid out in a way this line reader can edit without guessing.
type Refused<T> = Result<T, String>;

struct Layout {
    lines: Vec<String>,
    /// The parent's line, if the parent is there.
    parent: Option<usize>,
    /// Each child's name and (first line, line after its block), in the file's order.
    children: Vec<(String, (usize, usize))>,
    /// The children's indentation, and how much deeper a child's own lines go.
    indent: usize,
    unit: usize,
    /// The line after the parent's last content line.
    end: usize,
}

impl Layout {
    fn child(&self, name: &str) -> Option<(usize, usize)> {
        self.children
            .iter()
            .find(|(child, _)| child == name)
            .map(|(_, span)| *span)
    }
}

fn indent(line: &str) -> usize {
    line.len() - line.trim_start_matches(' ').len()
}

/// A line that carries YAML, not only whitespace or a comment.
fn content(line: &str) -> bool {
    let stripped = line.trim();
    !stripped.is_empty() && !stripped.starts_with('#')
}

/// The text's lines, each with its ending, as Python's `splitlines(keepends=True)` cuts them at
/// `\n`, `\r\n` and `\r`.
fn split_lines(text: &str) -> Vec<String> {
    let mut lines = Vec::new();
    let mut start = 0;
    let bytes = text.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        let end = match bytes[i] {
            b'\n' => i + 1,
            b'\r' if bytes.get(i + 1) == Some(&b'\n') => i + 2,
            b'\r' => i + 1,
            _ => {
                i += 1;
                continue;
            }
        };
        lines.push(text[start..end].to_owned());
        start = end;
        i = end;
    }
    if start < text.len() {
        lines.push(text[start..].to_owned());
    }
    lines
}

fn without_ending(line: &str) -> &str {
    line.trim_end_matches(['\r', '\n'])
}

/// The file's lines, refused where an indentation holds a tab or there is more than one document.
fn lines_of(text: &str) -> Refused<Vec<String>> {
    let lines = split_lines(text);
    for line in &lines {
        let lead = &line[..line.len() - line.trim_start_matches([' ', '\t']).len()];
        if lead.contains('\t') {
            return Err("an indentation holds a tab".to_owned());
        }
        if matches!(line.trim_end(), "---" | "...") {
            return Err("the file holds more than one YAML document".to_owned());
        }
    }
    Ok(lines)
}

/// What follows `key:` at the start of `line`, the key bare or quoted.
fn after_key<'a>(line: &'a str, key: &str) -> Option<&'a str> {
    [key.to_owned(), format!("\"{key}\""), format!("'{key}'")]
        .iter()
        .find_map(|head| line.strip_prefix(head.as_str())?.strip_prefix(':'))
}

/// The line of top-level `key` and what follows its colon (a comment cut off), or `None`.
fn find(lines: &[String], key: &str) -> Refused<Option<(usize, String)>> {
    let found: Vec<(usize, &str)> = lines
        .iter()
        .enumerate()
        .filter_map(|(i, line)| after_key(without_ending(line), key).map(|rest| (i, rest)))
        .collect();
    match found.as_slice() {
        [] => Ok(None),
        [(index, rest)] => {
            let rest = rest.trim();
            let rest = if rest.starts_with('#') { "" } else { rest };
            Ok(Some((*index, rest.to_owned())))
        }
        _ => Err(format!("\"{key}\" is there twice")),
    }
}

fn layout(text: &str, parent: &str) -> Refused<Layout> {
    let lines = lines_of(text)?;
    match find(&lines, parent)? {
        None => {
            let end = lines.len();
            Ok(Layout {
                lines,
                parent: None,
                children: Vec::new(),
                indent: 2,
                unit: 2,
                end,
            })
        }
        Some((_, rest)) if !rest.is_empty() => Err(format!(
            "\"{parent}\" has its value on its own line ({rest})"
        )),
        Some((index, _)) => children(lines, index),
    }
}

/// The line after the parent's last line indented deeper than it.
fn region_end(lines: &[String], parent: usize) -> usize {
    let mut end = parent + 1;
    for (i, line) in lines.iter().enumerate().skip(parent + 1) {
        if content(line) && indent(line) == 0 {
            break;
        }
        if content(line) {
            end = i + 1;
        }
    }
    end
}

fn anchor() -> &'static Regex {
    static ANCHOR: OnceLock<Regex> = OnceLock::new();
    ANCHOR.get_or_init(|| {
        Regex::new(r"(?:^|[\s:\-\[{,])[&*][\w-]|<<\s*:").expect("the pattern compiles")
    })
}

fn children(lines: Vec<String>, parent: usize) -> Refused<Layout> {
    let end = region_end(&lines, parent);
    let region: Vec<usize> = (parent + 1..end).filter(|&i| content(&lines[i])).collect();
    let depth = region.first().map_or(2, |&first| indent(&lines[first]));
    let mut starts = Vec::new();
    for &i in &region {
        let line = lines[i].split(" #").next().unwrap_or_default();
        if anchor().is_match(line) {
            return Err("an anchor or alias stands under the parent".to_owned());
        }
        if indent(line) < depth {
            return Err("a line under the parent is indented less than its children".to_owned());
        }
        if indent(line) == depth {
            if line.trim_start().starts_with('-') || !line.contains(':') {
                return Err("the parent's children are not a mapping".to_owned());
            }
            starts.push(i);
        }
    }
    let unit = unit(&lines, &starts, end, depth);
    Ok(Layout {
        children: blocks(&lines, &starts, end),
        parent: Some(parent),
        indent: depth,
        unit,
        end,
        lines,
    })
}

fn blocks(lines: &[String], starts: &[usize], end: usize) -> Vec<(String, (usize, usize))> {
    let mut blocks: Vec<(String, (usize, usize))> = Vec::new();
    for (n, &start) in starts.iter().enumerate() {
        let mut stop = starts.get(n + 1).copied().unwrap_or(end);
        while stop > start + 1 && !content(&lines[stop - 1]) {
            stop -= 1;
        }
        let key = lines[start].trim().split(':').next().unwrap_or_default();
        let key = key.trim_matches(['"', '\'']).to_owned();
        match blocks.iter_mut().find(|(name, _)| *name == key) {
            Some(known) => known.1 = (start, stop),
            None => blocks.push((key, (start, stop))),
        }
    }
    blocks
}

fn unit(lines: &[String], starts: &[usize], end: usize, depth: usize) -> usize {
    let from = starts.first().map_or(end, |first| first + 1);
    (from..end)
        .find(|&i| content(&lines[i]) && indent(&lines[i]) > depth)
        .map_or(2, |i| indent(&lines[i]) - depth)
}

fn render(layout: &Layout, name: &str, body: &[String]) -> Vec<String> {
    let pad = " ".repeat(layout.indent);
    let inner = " ".repeat(layout.indent + layout.unit);
    let mut block = vec![format!("{pad}{name}:\n")];
    block.extend(body.iter().map(|line| format!("{inner}{line}\n")));
    block
}

/// `text` with `parent.<name>` set to the mapping whose lines are `body` (relative indentation);
/// refused when taking it out again would not give back the file without it.
pub fn put_child(text: &str, parent: &str, name: &str, body: &[String]) -> Refused<String> {
    let layout = layout(text, parent)?;
    let mut lines = layout.lines.clone();
    let block = render(&layout, name, body);
    if let Some((start, stop)) = layout.child(name) {
        lines.splice(start..stop, block);
    } else if layout.parent.is_some() {
        lines.splice(layout.end..layout.end, block);
    } else {
        if let Some(last) = lines.last_mut().filter(|last| !last.ends_with('\n')) {
            last.push('\n');
        }
        lines.push(format!("{parent}:\n"));
        lines.extend(block);
    }
    let after = lines.concat();
    let base = drop_child(text, parent, name)?;
    let again = drop_child(&after, parent, name)?;
    if again != base && again != format!("{base}\n") {
        return Err(
            "taking the block out again would not give the file back; it was not changed"
                .to_owned(),
        );
    }
    Ok(after)
}

/// `text` without `parent.<name>`; the parent line goes too when nothing else is under it.
pub fn drop_child(text: &str, parent: &str, name: &str) -> Refused<String> {
    let layout = layout(text, parent)?;
    let (Some((start, stop)), Some(head)) = (layout.child(name), layout.parent) else {
        return Ok(text.to_owned());
    };
    let mut lines = layout.lines.clone();
    lines.drain(start..stop);
    let left = head + 1..layout.end - (stop - start);
    if layout.children.len() == 1 && !left.into_iter().any(|i| !lines[i].trim().is_empty()) {
        lines.remove(head);
    }
    Ok(lines.concat())
}

/// The lines of `parent.<name>` relative to the child's own indentation, or `None`.
pub fn child_lines(text: &str, parent: &str, name: &str) -> Refused<Option<Vec<String>>> {
    let layout = layout(text, parent)?;
    let Some((start, stop)) = layout.child(name) else {
        return Ok(None);
    };
    let cut = layout.indent + layout.unit;
    Ok(Some(
        layout.lines[start + 1..stop]
            .iter()
            .map(|line| without_ending(line).chars().skip(cut).collect())
            .collect(),
    ))
}

#[cfg(test)]
mod tests;
