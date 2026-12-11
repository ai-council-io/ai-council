//! One member of a JSON object, set or taken out, in a file that may carry comments and trailing
//! commas (JSONC) — every other byte stays as the person left it. Zed writes its `settings.json`
//! that way on its first start; VS Code and Kilo read theirs that way.
//!
//! `loads` reads such a file (`//` and `/* */` comments, trailing commas, a byte-order mark).
//! `set_member` and `drop_member` change the member at a path of object keys; the value is written
//! as JSON at the member's own indentation, with the file's own indent unit and trailing-comma habit.
//! Taking out what a set put in gives back the bytes, where the parent key was there before.
//!
//! What it does not do: edit inside an array; keep comments inside the member it replaces
//! (Council's own entry carries none); read anything but one object at the top. Anything else is
//! refused with why, and nothing is guessed.

use serde_json::{Map, Value};

/// Why a text is not one JSON-with-comments object this module can edit without guessing.
pub type Unreadable = String;

struct Member {
    key: String,
    /// The key's opening quote.
    start: usize,
    value: Node,
    /// The comma after the value.
    comma: Option<usize>,
}

struct Node {
    start: usize,
    end: usize,
    /// `None`: not an object.
    members: Option<Vec<Member>>,
    /// An object's `}`.
    close: usize,
}

impl Node {
    fn member(&self, key: &str) -> Option<&Member> {
        self.members
            .as_ref()?
            .iter()
            .find(|member| member.key == key)
    }
}

struct Scanner<'a> {
    text: &'a str,
    pos: usize,
}

impl Scanner<'_> {
    /// The next byte that is not whitespace or a comment (`None` at the end).
    fn peek(&mut self) -> Result<Option<u8>, Unreadable> {
        let text = self.text;
        let bytes = text.as_bytes();
        while self.pos < bytes.len() {
            let rest = &text[self.pos..];
            if matches!(bytes[self.pos], b' ' | b'\t' | b'\r' | b'\n') {
                self.pos += 1;
            } else if rest.starts_with('\u{feff}') {
                self.pos += '\u{feff}'.len_utf8();
            } else if rest.starts_with("//") {
                self.pos = rest
                    .find('\n')
                    .map_or(bytes.len(), |end| self.pos + end + 1);
            } else if let Some(comment) = rest.strip_prefix("/*") {
                let end = comment.find("*/").ok_or("a /* comment is not closed")?;
                self.pos += 2 + end + 2;
            } else {
                return Ok(Some(bytes[self.pos]));
            }
        }
        Ok(None)
    }

    fn value(&mut self) -> Result<(Node, Value), Unreadable> {
        match self.peek()? {
            Some(b'{') => self.object(),
            Some(b'[') => self.array(),
            Some(b'"') => self
                .string()
                .map(|(node, text)| (node, Value::String(text))),
            _ => self.scalar(),
        }
    }

    fn leaf(&self, start: usize) -> Node {
        Node {
            start,
            end: self.pos,
            members: None,
            close: 0,
        }
    }

    fn string(&mut self) -> Result<(Node, String), Unreadable> {
        let (start, bytes) = (self.pos, self.text.as_bytes());
        let mut at = start + 1;
        while at < bytes.len() && bytes[at] != b'"' {
            at += if bytes[at] == b'\\' { 2 } else { 1 };
        }
        if at >= bytes.len() {
            return Err(format!("a string is not closed at offset {start}"));
        }
        self.pos = at + 1;
        let text = serde_json::from_str(&self.text[start..self.pos])
            .map_err(|error| format!("a string at offset {start} is not JSON: {error}"))?;
        Ok((self.leaf(start), text))
    }

    fn scalar(&mut self) -> Result<(Node, Value), Unreadable> {
        let start = self.pos;
        let rest = &self.text[start..];
        for (word, value) in [
            ("true", Value::Bool(true)),
            ("false", Value::Bool(false)),
            ("null", Value::Null),
        ] {
            if rest.starts_with(word) {
                self.pos = start + word.len();
                return Ok((self.leaf(start), value));
            }
        }
        let length = number_length(rest.as_bytes());
        if length == 0 {
            return Err(format!("no JSON value at offset {start}"));
        }
        self.pos = start + length;
        let number = serde_json::from_str(&rest[..length])
            .map_err(|error| format!("a number at offset {start} is not JSON: {error}"))?;
        Ok((self.leaf(start), number))
    }

    fn array(&mut self) -> Result<(Node, Value), Unreadable> {
        let start = self.pos;
        self.pos += 1;
        let mut items = Vec::new();
        while self.peek()? != Some(b']') {
            items.push(self.value()?.1);
            match self.peek()? {
                Some(b',') => self.pos += 1,
                Some(b']') => {}
                _ => return Err(format!("a ',' or ']' was expected at offset {}", self.pos)),
            }
        }
        self.pos += 1;
        Ok((self.leaf(start), Value::Array(items)))
    }

    fn object(&mut self) -> Result<(Node, Value), Unreadable> {
        let start = self.pos;
        self.pos += 1;
        let (mut members, mut doc) = (Vec::new(), Map::new());
        while self.peek()? != Some(b'}') {
            let (member, value) = self.member()?;
            if doc.contains_key(&member.key) {
                return Err(format!("\"{}\" is there twice", member.key));
            }
            doc.insert(member.key.clone(), value);
            members.push(member);
        }
        let close = self.pos;
        self.pos += 1;
        let node = Node {
            start,
            end: self.pos,
            members: Some(members),
            close,
        };
        Ok((node, Value::Object(doc)))
    }

    fn member(&mut self) -> Result<(Member, Value), Unreadable> {
        if self.peek()? != Some(b'"') {
            return Err(format!("a key was expected at offset {}", self.pos));
        }
        let start = self.pos;
        let key = self.string()?.1;
        if self.peek()? != Some(b':') {
            return Err(format!("a ':' was expected after \"{key}\""));
        }
        self.pos += 1;
        let (value, parsed) = self.value()?;
        let comma = match self.peek()? {
            Some(b',') => {
                self.pos += 1;
                Some(self.pos - 1)
            }
            Some(b'}') => None,
            _ => return Err(format!("a ',' or '}}' was expected after \"{key}\"")),
        };
        let member = Member {
            key,
            start,
            value,
            comma,
        };
        Ok((member, parsed))
    }
}

/// The length of the JSON number `-?(0|[1-9][0-9]*)(.[0-9]+)?([eE][+-]?[0-9]+)?` at the start of
/// `bytes`; 0 when there is none.
fn number_length(bytes: &[u8]) -> usize {
    let digits = |from: usize| {
        bytes[from.min(bytes.len())..]
            .iter()
            .take_while(|b| b.is_ascii_digit())
            .count()
    };
    let mut at = usize::from(bytes.first() == Some(&b'-'));
    match bytes.get(at) {
        Some(b'0') => at += 1,
        Some(b'1'..=b'9') => at += digits(at),
        _ => return 0,
    }
    if bytes.get(at) == Some(&b'.') && digits(at + 1) > 0 {
        at += 1 + digits(at + 1);
    }
    if matches!(bytes.get(at), Some(b'e' | b'E')) {
        let sign = usize::from(matches!(bytes.get(at + 1), Some(b'+' | b'-')));
        if digits(at + 1 + sign) > 0 {
            at += 1 + sign + digits(at + 1 + sign);
        }
    }
    at
}

fn parse(text: &str) -> Result<(Option<Node>, Map<String, Value>), Unreadable> {
    let mut scanner = Scanner { text, pos: 0 };
    match scanner.peek()? {
        None => return Ok((None, Map::new())),
        Some(b'{') => {}
        Some(_) => return Err("the file is not one JSON object".to_owned()),
    }
    let (node, doc) = scanner.value()?;
    if scanner.peek()?.is_some() {
        return Err(format!("text follows the object at offset {}", scanner.pos));
    }
    match doc {
        Value::Object(doc) => Ok((Some(node), doc)),
        _ => Err("the file is not one JSON object".to_owned()),
    }
}

/// The object in `text` (`{}` when there is none).
pub fn loads(text: &str) -> Result<Map<String, Value>, Unreadable> {
    parse(text).map(|(_, doc)| doc)
}

// --- writing ------------------------------------------------------------------------------------

fn line_start(text: &str, pos: usize) -> usize {
    text[..pos].rfind('\n').map_or(0, |at| at + 1)
}

fn indent_of(text: &str, pos: usize) -> &str {
    let line = &text[line_start(text, pos)..];
    &line[..line.len() - line.trim_start_matches([' ', '\t']).len()]
}

fn starts_line(text: &str, pos: usize) -> bool {
    text[line_start(text, pos)..pos]
        .trim_matches([' ', '\t'])
        .is_empty()
}

fn first(node: &Node) -> Option<&Member> {
    node.members.as_ref()?.first()
}

/// The file's indent unit: the indentation of its first member on a line of its own.
fn unit(text: &str, root: &Node) -> String {
    match first(root) {
        Some(member)
            if starts_line(text, member.start) && !indent_of(text, member.start).is_empty() =>
        {
            indent_of(text, member.start).to_owned()
        }
        _ => "  ".to_owned(),
    }
}

/// Where a member of `node` starts its lines: as its first member does, else one unit in.
fn member_indent(text: &str, node: &Node, unit: &str) -> String {
    match first(node) {
        Some(member) if starts_line(text, member.start) => indent_of(text, member.start).to_owned(),
        _ => format!("{}{unit}", indent_of(text, node.start)),
    }
}

/// `value` as `json.dumps(value, indent=unit, ensure_ascii=False)` writes it, its later lines
/// starting at `indent`.
fn dump(value: &Value, indent: &str, unit: &str) -> String {
    let mut out = String::new();
    pretty(value, unit, 0, &mut out);
    out.replace('\n', &format!("\n{indent}"))
}

fn pretty(value: &Value, unit: &str, depth: usize, out: &mut String) {
    let (open, close, items): (char, char, Vec<(Option<&String>, &Value)>) = match value {
        Value::Array(items) => ('[', ']', items.iter().map(|item| (None, item)).collect()),
        Value::Object(members) => (
            '{',
            '}',
            members.iter().map(|(k, v)| (Some(k), v)).collect(),
        ),
        scalar => return out.push_str(&scalar.to_string()),
    };
    out.push(open);
    for (at, (key, item)) in items.iter().enumerate() {
        out.push_str(if at == 0 { "\n" } else { ",\n" });
        out.push_str(&unit.repeat(depth + 1));
        if let Some(key) = key {
            out.push_str(&format!("{}: ", Value::String((*key).clone())));
        }
        pretty(item, unit, depth + 1, out);
    }
    if !items.is_empty() {
        out.push('\n');
        out.push_str(&unit.repeat(depth));
    }
    out.push(close);
}

fn nest(path: &[&str], value: &Value) -> Value {
    path.iter().rev().fold(value.clone(), |inner, key| {
        let mut object = Map::new();
        object.insert((*key).to_owned(), inner);
        Value::Object(object)
    })
}

/// `text` with the member at `path` set to `value`; objects on the way are added.
pub fn set_member(text: &str, path: &[&str], value: &Value) -> Result<String, Unreadable> {
    let (root, _) = parse(text)?;
    let Some(root) = root else {
        return Ok(format!("{}\n", dump(&nest(path, value), "", "  ")));
    };
    let unit = unit(text, &root);
    let mut node = &root;
    for (depth, key) in path.iter().enumerate() {
        let Some(member) = node.member(key) else {
            return Ok(insert(
                text,
                node,
                key,
                &nest(&path[depth + 1..], value),
                &unit,
            ));
        };
        if depth == path.len() - 1 {
            let written = dump(value, &member_indent(text, node, &unit), &unit);
            let (start, end) = (member.value.start, member.value.end);
            return Ok(format!("{}{written}{}", &text[..start], &text[end..]));
        }
        if member.value.members.is_none() {
            return Err(format!("\"{key}\" is not an object"));
        }
        node = &member.value;
    }
    Err("an empty path".to_owned())
}

fn insert(text: &str, node: &Node, key: &str, value: &Value, unit: &str) -> String {
    let members = node.members.as_deref().unwrap_or_default();
    let (outer, indent) = (indent_of(text, node.start), member_indent(text, node, unit));
    let item = format!(
        "{}: {}",
        Value::String(key.to_owned()),
        dump(value, &indent, unit)
    );
    let Some(last) = members.last() else {
        let inside = &text[node.start + 1..node.close];
        if inside.trim().is_empty() {
            let (head, tail) = (&text[..node.start], &text[node.end..]);
            return format!("{head}{{\n{indent}{item}\n{outer}}}{tail}");
        }
        let (head, tail) = (&text[..=node.start], &text[node.close..]);
        return format!("{head}\n{indent}{item}{inside}{tail}");
    };
    let trailing = last.comma.is_some();
    let end = last.value.end;
    if starts_line(text, node.close) {
        let close_line = line_start(text, node.close);
        let comma = if trailing { "" } else { "," };
        let after = if trailing { "," } else { "" };
        let (head, gap, tail) = (&text[..end], &text[end..close_line], &text[close_line..]);
        return format!("{head}{comma}{gap}{indent}{item}{after}\n{tail}");
    }
    if trailing {
        return format!("{} {item},{}", &text[..node.close], &text[node.close..]);
    }
    format!("{}, {item}{}", &text[..end], &text[end..])
}

/// `text` without the member at `path`; unchanged when it is not there.
pub fn drop_member(text: &str, path: &[&str]) -> Result<String, Unreadable> {
    let (root, _) = parse(text)?;
    let mut node = root.as_ref();
    let mut found = None;
    for key in path {
        let Some(member) = node.and_then(|node| node.member(key)) else {
            return Ok(text.to_owned());
        };
        found = node.map(|parent| (parent, member));
        node = Some(&member.value);
    }
    let Some((parent, member)) = found else {
        return Ok(text.to_owned());
    };
    let members = parent.members.as_deref().unwrap_or_default();
    if let [only] = members {
        let (start, end) = span(text, only);
        let left = format!(
            "{}{}",
            &text[parent.start + 1..start],
            &text[end..parent.close]
        );
        if left.trim().is_empty() {
            // `insert` writes a member into an empty object on lines of its own; `{}` is what was.
            return Ok(format!(
                "{}{{}}{}",
                &text[..parent.start],
                &text[parent.end..]
            ));
        }
    }
    Ok(cut(text, members, member))
}

/// What taking `member` out removes: its whole line when it has one, else it and the blanks beside it.
fn span(text: &str, member: &Member) -> (usize, usize) {
    let mut end = member.comma.map_or(member.value.end, |comma| comma + 1);
    let mut start = member.start;
    let blank = |at: usize| matches!(text.as_bytes().get(at), Some(b' ' | b'\t'));
    if starts_line(text, start) {
        if let Some(newline) = text[end..].find('\n') {
            if text[end..end + newline]
                .trim_matches([' ', '\t'])
                .is_empty()
            {
                start = line_start(text, start);
                end += newline + 1;
            }
        }
    } else if blank(end) {
        while blank(end) {
            end += 1;
        }
    } else {
        while start > 0 && blank(start - 1) {
            start -= 1;
        }
    }
    (start, end)
}

fn cut(text: &str, members: &[Member], member: &Member) -> String {
    let (start, end) = span(text, member);
    let mut out = format!("{}{}", &text[..start], &text[end..]);
    let index = members
        .iter()
        .position(|other| other.start == member.start)
        .unwrap_or_default();
    let is_last = index + 1 == members.len();
    if let (true, None, Some(previous)) = (is_last, member.comma, index.checked_sub(1)) {
        if let Some(comma) = members[previous].comma {
            out.replace_range(comma..=comma, "");
        }
    }
    out
}

#[cfg(test)]
#[path = "jsonc_tests.rs"]
mod tests;
