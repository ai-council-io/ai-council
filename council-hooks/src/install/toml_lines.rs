//! The line scanner under `toml_table`: a TOML text cut into lines as Python's `splitlines` cuts
//! them (ends kept), whether each line starts inside a multi-line string, and the table header or
//! dotted key a line opens with. It reads only what finding a table needs; it is not a TOML parser.

/// Python's `str.splitlines(keepends=True)`.
pub fn split_lines(text: &str) -> Vec<String> {
    let chars: Vec<char> = text.chars().collect();
    let mut lines = Vec::new();
    let (mut start, mut at) = (0, 0);
    while at < chars.len() {
        let end = match chars[at] {
            '\r' if chars.get(at + 1) == Some(&'\n') => at + 2,
            '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}' | '\u{1d}' | '\u{1e}' | '\u{85}'
            | '\u{2028}' | '\u{2029}' => at + 1,
            _ => {
                at += 1;
                continue;
            }
        };
        lines.push(chars[start..end].iter().collect());
        (start, at) = (end, end);
    }
    if start < chars.len() {
        lines.push(chars[start..].iter().collect());
    }
    lines
}

/// Each line with its number and whether it starts outside a multi-line string.
pub fn scanned(lines: &[String]) -> Vec<(usize, &str, bool)> {
    let mut out = Vec::with_capacity(lines.len());
    let mut state = "";
    for (number, line) in lines.iter().enumerate() {
        out.push((number, line.as_str(), state.is_empty()));
        let chars: Vec<char> = line.chars().collect();
        state = string_state_after(&chars, state);
    }
    out
}

/// Every table header: where its table starts, where it ends, its path. A table ends before the
/// comment lines right above the next header: they speak of that header (Council's mark does).
pub fn tables(lines: &[String]) -> Vec<(usize, usize, Vec<String>)> {
    let scan = scanned(lines);
    let starts: Vec<(usize, Vec<String>)> = scan
        .iter()
        .filter(|(_, _, outside)| *outside)
        .filter_map(|(number, line, _)| header_path(line).map(|table| (*number, table)))
        .collect();
    let ends = starts
        .iter()
        .skip(1)
        .map(|(start, _)| comments_above(&scan, *start))
        .chain([lines.len()]);
    starts
        .iter()
        .zip(ends)
        .map(|((start, table), end)| (*start, end, table.clone()))
        .collect()
}

/// Where the run of comment lines right above the header at `header` starts (`header` when none).
fn comments_above(scan: &[(usize, &str, bool)], header: usize) -> usize {
    let mut start = header;
    while start > 0 && scan[start - 1].2 && py_lstrip(scan[start - 1].1).starts_with('#') {
        start -= 1;
    }
    start
}

/// The multi-line string (`"""` or `'''`) open at the end of `line`, or `""`.
fn string_state_after(line: &[char], state: &'static str) -> &'static str {
    let mut state = state;
    let mut at = 0;
    while at < line.len() {
        if !state.is_empty() {
            match closing(line, at, state) {
                None => return state,
                Some(close) => (at, state) = (close + 3, ""),
            }
        } else if opens(line, at, "\"\"\"") {
            (state, at) = ("\"\"\"", at + 3);
        } else if opens(line, at, "'''") {
            (state, at) = ("'''", at + 3);
        } else if line[at] == '#' {
            return "";
        } else if line[at] == '"' || line[at] == '\'' {
            at = after_quoted(line, at);
        } else {
            at += 1;
        }
    }
    state
}

fn opens(line: &[char], at: usize, quote: &str) -> bool {
    let quote: Vec<char> = quote.chars().collect();
    line.get(at..at + 3) == Some(quote.as_slice())
}

fn closing(line: &[char], at: usize, quote: &str) -> Option<usize> {
    let mut start = at;
    loop {
        let found = (start..line.len()).find(|&i| opens(line, i, quote))?;
        if quote == "'''" || !escaped(line, found) {
            return Some(found);
        }
        start = found + 1;
    }
}

fn escaped(line: &[char], at: usize) -> bool {
    line[..at].iter().rev().take_while(|c| **c == '\\').count() % 2 == 1
}

/// Where the quoted string that opens at `at` ends (one past its closing quote, as Python's
/// `_after_quoted` answers — past the end of the line when it is not closed).
fn after_quoted(line: &[char], at: usize) -> usize {
    let quote = line[at];
    let mut end = at + 1;
    while end < line.len() && line[end] != quote {
        end += if quote == '"' && line[end] == '\\' {
            2
        } else {
            1
        };
    }
    end + 1
}

/// The path of a table header line, `[a.b]` or `[[a.b]]`; `None` for any other line.
pub fn header_path(line: &str) -> Option<Vec<String>> {
    let stripped = py_strip(line);
    let opening = if stripped.starts_with("[[") {
        "[["
    } else {
        "["
    };
    let (path, rest) = key_path(stripped.strip_prefix(opening)?)?;
    let closing = if opening == "[[" { "]]" } else { "]" };
    let after = py_strip(py_strip(&rest).strip_prefix(closing)?);
    (after.is_empty() || after.starts_with('#')).then_some(path)
}

/// A dotted key at the start of `text` and what follows it; `None` when there is none.
pub fn key_path(text: &str) -> Option<(Vec<String>, String)> {
    let mut parts = Vec::new();
    let mut rest = py_lstrip(text).to_owned();
    loop {
        let (part, after) = one_key(&rest)?;
        parts.push(part);
        rest = py_lstrip(&after).to_owned();
        match rest.strip_prefix('.') {
            Some(more) => rest = py_lstrip(more).to_owned(),
            None => return (rest.starts_with(['=', ']'])).then_some((parts, rest)),
        }
    }
}

fn one_key(text: &str) -> Option<(String, String)> {
    if let Some(inner) = text.strip_prefix('\'') {
        let end = inner.find('\'')?;
        return Some((inner[..end].to_owned(), inner[end + 1..].to_owned()));
    }
    if text.starts_with('"') {
        let chars: Vec<char> = text.chars().collect();
        let end = after_quoted(&chars, 0).min(chars.len());
        let quoted: String = chars[..end].iter().collect();
        let name = serde_json::from_str::<String>(&quoted).ok()?;
        return Some((name, chars[end..].iter().collect()));
    }
    let bare = text
        .find(|c: char| !(c.is_ascii_alphanumeric() || c == '_' || c == '-'))
        .unwrap_or(text.len());
    (bare > 0).then(|| (text[..bare].to_owned(), text[bare..].to_owned()))
}

/// Python's `str.isspace`: Rust's whitespace and the four separators Python adds.
fn is_py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

fn py_lstrip(text: &str) -> &str {
    text.trim_start_matches(is_py_space)
}

fn py_strip(text: &str) -> &str {
    text.trim_matches(is_py_space)
}
