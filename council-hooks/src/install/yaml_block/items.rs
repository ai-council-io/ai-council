//! One item of a top-level list — the retired Aider's `read:` (HK-D19) — in flow form
//! (`read: [a, b]`) or block form (`read:` then `- a` lines), taken out line by line. Nothing writes
//! such an item any more: an earlier install's is taken out, and a list the line reader cannot be
//! sure of is refused rather than guessed at.

use super::{content, find, indent, lines_of, Refused};

/// The text of a scalar item as YAML reads it: double-quoted as JSON, single-quoted with `''` for a
/// quote, plain as written.
fn scalar(word: &str) -> Refused<String> {
    let word = word.trim();
    if word.starts_with('"') {
        return serde_json::from_str(word)
            .map_err(|_| format!("a quoted item of the list cannot be read ({word})"));
    }
    if let Some(inner) = word.strip_prefix('\'') {
        let inner = inner.strip_suffix('\'').unwrap_or(inner);
        return Ok(inner.replace("''", "'"));
    }
    Ok(word.to_owned())
}

/// The raw items of a one-line flow list `[…]`, split at commas outside quotes; refused when it
/// nests, or a quoted item holds a comma or a quote of its own.
fn flow_words(rest: &str) -> Refused<Vec<String>> {
    let inner = rest
        .strip_prefix('[')
        .and_then(|rest| rest.strip_suffix(']'))
        .unwrap_or_default();
    let (mut words, mut word, mut quote) = (Vec::new(), String::new(), None::<char>);
    for char in inner.chars() {
        if let Some(open) = quote {
            word.push(char);
            if char == open {
                quote = None;
            } else if char == ',' {
                return Err("a quoted item of the list holds a comma".to_owned());
            }
        } else if char == '"' || char == '\'' {
            word.push(char);
            quote = Some(char);
        } else if "[]{}".contains(char) {
            return Err("the list nests another".to_owned());
        } else if char == ',' {
            words.push(std::mem::take(&mut word));
        } else {
            word.push(char);
        }
    }
    if quote.is_some() {
        return Err("a quoted item of the list is not closed".to_owned());
    }
    words.push(word);
    Ok(words.into_iter().filter(|w| !w.trim().is_empty()).collect())
}

fn flow_items(rest: &str) -> Refused<Vec<String>> {
    flow_words(rest)?.iter().map(|word| scalar(word)).collect()
}

fn is_flow(rest: &str) -> bool {
    rest.starts_with('[') && rest.ends_with(']')
}

/// The indentation of the block list under `lines[index]` and its item lines.
fn block_items(lines: &[String], index: usize) -> Refused<(Option<usize>, Vec<usize>)> {
    let (mut items, mut depth) = (Vec::new(), None::<usize>);
    for (i, line) in lines.iter().enumerate().skip(index + 1) {
        if !content(line) {
            continue;
        }
        let item = line.trim_start().starts_with("- ");
        if depth.is_none() && item {
            depth = Some(indent(line));
        }
        if item && depth == Some(indent(line)) {
            items.push(i);
        } else if indent(line) > depth.unwrap_or(0) {
            return Err("a list item spans more than one line".to_owned());
        } else {
            break;
        }
    }
    Ok((depth, items))
}

fn item_of(line: &str) -> Refused<String> {
    scalar(line.trim().get(2..).unwrap_or_default())
}

/// `text` without `item` in the list `key`; the key goes too when Council's item was its last.
pub fn drop_item(text: &str, key: &str, item: &str) -> Refused<String> {
    let mut lines = lines_of(text)?;
    let Some((index, rest)) = find(&lines, key)? else {
        return Ok(text.to_owned());
    };
    if is_flow(&rest) {
        return drop_flow(lines, index, &rest, item);
    }
    if !rest.is_empty() {
        return Ok(text.to_owned());
    }
    let (_, items) = block_items(&lines, index)?;
    let mut mine = None;
    for &i in &items {
        if item_of(&lines[i])? == item {
            mine = Some(i);
            break;
        }
    }
    let Some(mine) = mine else {
        return Ok(text.to_owned());
    };
    lines.remove(mine);
    if items.len() == 1 {
        lines.remove(index);
    }
    Ok(lines.concat())
}

fn drop_flow(mut lines: Vec<String>, index: usize, rest: &str, item: &str) -> Refused<String> {
    if !flow_items(rest)?.iter().any(|known| known == item) {
        return Ok(lines.concat());
    }
    let mut kept = Vec::new();
    for word in flow_words(rest)? {
        if scalar(&word)? != item {
            kept.push(word);
        }
    }
    let line = &lines[index];
    let (open, close) = (
        line.find('[').unwrap_or_default(),
        line.rfind(']').unwrap_or(line.len()),
    );
    let joined = kept.join(",");
    lines[index] = format!("{}{}{}", &line[..=open], joined.trim_end(), &line[close..]);
    Ok(lines.concat())
}
