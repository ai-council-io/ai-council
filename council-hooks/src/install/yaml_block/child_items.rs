//! One item of the block list a child holds — Hermes's `hooks.pre_llm_call` —: the items `ours`
//! recognises are Council's and replaced, every other item kept as it stands; the branch is written
//! back through `put_child`, with its self-check. A child holding its value on its own line
//! (`pre_llm_call: []`) or anything but a block list is refused.

use super::{child_lines, content, drop_child, layout, put_child, Refused};

/// The lines of `parent.<name>`, refused when the child holds its value on its own line.
fn child_body(text: &str, parent: &str, name: &str) -> Refused<Option<Vec<String>>> {
    let layout = layout(text, parent)?;
    let Some((start, _)) = layout.child(name) else {
        return Ok(None);
    };
    let after = layout.lines[start]
        .split_once(':')
        .map_or("", |(_, rest)| rest);
    let head = after.split(" #").next().unwrap_or_default().trim();
    if !head.is_empty() {
        return Err(format!(
            "\"{parent}.{name}\" holds its value on its own line ({head})"
        ));
    }
    child_lines(text, parent, name)
}

/// The lines before the first item, and each item of the block list `body` as its lines.
type Items = (Vec<String>, Vec<Vec<String>>);

fn items(body: &[String]) -> Refused<Items> {
    let (mut head, mut items): (Vec<String>, Vec<Vec<String>>) = (Vec::new(), Vec::new());
    for line in body {
        if line.starts_with("- ") {
            items.push(vec![line.clone()]);
        } else if let Some(last) = items
            .last_mut()
            .filter(|_| line.starts_with("  ") || !content(line))
        {
            last.push(line.clone());
        } else if items.is_empty() && !content(line) {
            head.push(line.clone());
        } else {
            return Err("the child holds something other than a block list of items".to_owned());
        }
    }
    Ok((head, items))
}

/// `text` with `item` (its lines, relative to the list) the last of the list `parent.<name>`; an
/// item `ours` recognises is taken out first, every other one kept as it stands.
pub fn put_child_item(
    text: &str,
    parent: &str,
    name: &str,
    item: &[String],
    ours: impl Fn(&[String]) -> bool,
) -> Refused<String> {
    let body = child_body(text, parent, name)?;
    let (head, items) = items(body.as_deref().unwrap_or_default())?;
    let mut wanted = head;
    for kept in items.iter().filter(|kept| !ours(kept)) {
        wanted.extend(kept.iter().cloned());
    }
    wanted.extend(item.iter().cloned());
    if body.as_ref() == Some(&wanted) {
        return Ok(text.to_owned());
    }
    put_child(text, parent, name, &wanted)
}

/// `text` without the items `ours` recognises in `parent.<name>`; the child goes when none is left.
pub fn drop_child_item(
    text: &str,
    parent: &str,
    name: &str,
    ours: impl Fn(&[String]) -> bool,
) -> Refused<String> {
    let Some(body) = child_body(text, parent, name)? else {
        return Ok(text.to_owned());
    };
    let (head, items) = items(&body)?;
    let kept: Vec<&Vec<String>> = items.iter().filter(|item| !ours(item)).collect();
    if kept.len() == items.len() {
        return Ok(text.to_owned());
    }
    if kept.is_empty() {
        return drop_child(text, parent, name);
    }
    let mut wanted = head;
    for item in kept {
        wanted.extend(item.iter().cloned());
    }
    put_child(text, parent, name, &wanted)
}
