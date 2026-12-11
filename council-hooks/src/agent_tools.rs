//! Does a Claude Code SUBAGENT have Council's knowledge-base tools? `agent_tools.py` (16a1ad7c)
//! ported rule for rule (HK-3.2): from its definition (`tools` / `disallowedTools` of the
//! frontmatter the client uses for that `agent_type` — the project's `.claude/agents` nearest the
//! working directory first, then the user's), else from its own transcript (the deferred-tools
//! attachments and the tool calls the client writes), else `unknown` — which the gate refuses on
//! exactly as before.
//!
//! What it does not do: read a definition's frontmatter beyond `key: value` lines and `- item`
//! lists; read a tool name out of TEXT (the gate's own refusal quotes one); know an agent type the
//! client builds in. Where the Python raised, it answered `unknown` naming the exception's class,
//! and so does this — the same class for the same record.

use std::collections::BTreeSet;
use std::path::Path;

use serde_json::Value;

use crate::env::Env;
use crate::kb_waiver::{contains, py_str, truthy};
use crate::mcp_registration::{abspath, dirname};

const SERVER: &str = "ai-council";
const PREFIX: &str = "mcp__ai-council__";

/// The subagent asked about, as the gate knows it.
pub struct Subagent<'a> {
    pub env: &'a Env,
    /// Its own transcript.
    pub transcript: &'a str,
    pub agent_type: &'a str,
    pub project_dir: &'a str,
    /// The process's working directory, which a relative project directory is read from.
    pub cwd: &'a Path,
}

/// `yes`, `no` or `unknown`, and why — the two fields `agent_tools.py` printed.
pub fn verdict(agent: &Subagent, kb_tools: &str) -> (String, String) {
    match judged(agent, kb_tools) {
        Ok((answer, why)) => (answer.to_owned(), why),
        Err(class) => (
            "unknown".to_owned(),
            format!("agent_tools.py failed: {class}"),
        ),
    }
}

/// The verdict, or the class of the exception the Python raised.
type Judged = Result<(&'static str, String), &'static str>;

fn judged(agent: &Subagent, kb_tools: &str) -> Judged {
    let (transcript, agent_type) = (agent.transcript, agent.agent_type);
    let kb: Vec<String> = kb_tools
        .split('|')
        .filter(|t| !t.is_empty())
        .map(|t| format!("{PREFIX}{t}"))
        .collect();
    if kb.is_empty() {
        return Ok(("unknown", "no knowledge-base tools were named".to_owned()));
    }
    if !agent_type.is_empty() {
        if let Some((path, front)) = definition(agent)? {
            match from_definition(&front, &kb) {
                Some("no") => {
                    return Ok(("no", format!("its definition, {path}, grants none of them")))
                }
                Some(_) => return Ok(("yes", format!("its definition, {path}, grants one"))),
                None => {}
            }
        }
    }
    if transcript.is_empty() || !Path::new(transcript).is_file() {
        return Ok(("unknown", "it has no transcript yet".to_owned()));
    }
    from_transcript(Path::new(transcript), &kb)
}

/// A frontmatter: `tools` and `disallowedTools` as lists, every other key as text.
#[derive(Default)]
struct Front {
    lists: Vec<(String, Vec<String>)>,
    texts: Vec<(String, String)>,
}

impl Front {
    fn list(&self, key: &str) -> Option<&Vec<String>> {
        self.lists
            .iter()
            .rev()
            .find(|(k, _)| k == key)
            .map(|(_, v)| v)
    }

    fn set_text(&mut self, key: &str, value: String) {
        self.lists.retain(|(k, _)| k != key);
        self.texts.retain(|(k, _)| k != key);
        self.texts.push((key.to_owned(), value));
    }

    fn set_list(&mut self, key: &str, value: Vec<String>) {
        self.lists.retain(|(k, _)| k != key);
        self.texts.retain(|(k, _)| k != key);
        self.lists.push((key.to_owned(), value));
    }
}

/// A `tools` / `disallowedTools` value in either spelling the client accepts.
fn entries(value: &str) -> Vec<String> {
    let value = value.trim();
    let value = match value.strip_prefix('[').and_then(|v| v.strip_suffix(']')) {
        Some(inner) => inner,
        None => value,
    };
    value
        .split(',')
        .map(|p| unquote(p.trim()).to_owned())
        .filter(|p| !p.is_empty())
        .collect()
}

fn unquote(text: &str) -> &str {
    text.trim_matches(['\'', '"'])
}

fn frontmatter(path: &Path) -> Front {
    let mut front = Front::default();
    let Ok(text) = std::fs::read_to_string(path) else {
        return front;
    };
    let lines = splitlines(&text);
    if lines.first().is_none_or(|first| first.trim() != "---") {
        return front;
    }
    let mut key = String::new();
    for line in &lines[1..] {
        if line.trim() == "---" {
            break;
        }
        front_line(&mut front, &mut key, line);
    }
    front
}

/// One line inside the `---` block: a `- item` of the last key's list, or a `key: value`.
fn front_line(front: &mut Front, key: &mut String, line: &str) {
    let stripped = line.trim();
    if stripped.starts_with("- ") && !key.is_empty() {
        let item = unquote(stripped[2..].trim()).to_owned();
        if let Some((_, list)) = front.lists.iter_mut().find(|(k, _)| k == key) {
            list.push(item);
        }
        return;
    }
    if !line.contains(':') || line.chars().next().is_some_and(char::is_whitespace) {
        return;
    }
    let (name, value) = line.split_once(':').unwrap_or((line, ""));
    *key = name.trim().to_owned();
    match key.as_str() {
        "tools" | "disallowedTools" => front.set_list(key, entries(value)),
        _ => front.set_text(key, unquote(value.trim()).to_owned()),
    }
}

/// Python's `str.splitlines()`: every line break it knows, `\r\n` as one.
fn splitlines(text: &str) -> Vec<&str> {
    let breaks = [
        '\n', '\r', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}',
        '\u{2029}',
    ];
    let mut lines = Vec::new();
    let mut start = 0;
    let mut chars = text.char_indices().peekable();
    while let Some((i, c)) = chars.next() {
        if !breaks.contains(&c) {
            continue;
        }
        lines.push(&text[start..i]);
        let mut end = i + c.len_utf8();
        if c == '\r' && chars.peek().is_some_and(|(_, n)| *n == '\n') {
            chars.next();
            end += 1;
        }
        start = end;
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    lines
}

type Found = Result<Option<(String, Front)>, &'static str>;

/// The definition the client would use: identified by its frontmatter `name`, the project's
/// `.claude/agents` nearest the working directory first, then the user's.
fn definition(agent: &Subagent) -> Found {
    let env = agent.env;
    let config = env
        .get("CLAUDE_CONFIG_DIR")
        .map_or_else(|| join(env.home().unwrap_or(""), ".claude"), str::to_owned);
    let mut places = Vec::new();
    let dir = if agent.project_dir.is_empty() {
        "."
    } else {
        agent.project_dir
    };
    let mut here = abspath(dir, agent.cwd);
    loop {
        places.push(join(&join(&here, ".claude"), "agents"));
        let parent = dirname(&here);
        if parent == here {
            break;
        }
        here = parent;
    }
    places.push(join(&config, "agents"));
    let mut seen = BTreeSet::new();
    for place in places {
        if !Path::new(&place).is_dir() || !seen.insert(place.clone()) {
            continue;
        }
        if let Some(found) = in_place(&place, agent.agent_type)? {
            return Ok(Some(found));
        }
    }
    Ok(None)
}

fn in_place(place: &str, agent_type: &str) -> Found {
    let listing = std::fs::read_dir(place).map_err(|e| os_error_class(&e))?;
    let mut names: Vec<String> = listing
        .flatten()
        .map(|e| e.file_name().to_string_lossy().into_owned())
        .collect();
    names.sort();
    for name in names.into_iter().filter(|n| n.ends_with(".md")) {
        let path = join(place, &name);
        let front = frontmatter(Path::new(&path));
        if front
            .texts
            .iter()
            .rev()
            .find(|(k, _)| k == "name")
            .is_some_and(|(_, v)| v == agent_type)
        {
            return Ok(Some((path, front)));
        }
    }
    Ok(None)
}

fn os_error_class(error: &std::io::Error) -> &'static str {
    match error.kind() {
        std::io::ErrorKind::PermissionDenied => "PermissionError",
        std::io::ErrorKind::NotFound => "FileNotFoundError",
        std::io::ErrorKind::NotADirectory => "NotADirectoryError",
        _ => "OSError",
    }
}

/// Does one `tools` / `disallowedTools` entry name this tool?
fn grants(pattern: &str, tool: &str) -> bool {
    pattern == tool || ["mcp__ai-council", "mcp__ai-council__*", "mcp__*", "*"].contains(&pattern)
}

fn from_definition(front: &Front, kb: &[String]) -> Option<&'static str> {
    let removed = front.list("disallowedTools").cloned().unwrap_or_default();
    let left: Vec<&String> = kb
        .iter()
        .filter(|t| !removed.iter().any(|p| grants(p, t)))
        .collect();
    if left.is_empty() {
        return Some("no");
    }
    match front.list("tools") {
        Some(tools) if !tools.is_empty() => {
            Some(if tools.iter().any(|p| left.iter().any(|t| grants(p, t))) {
                "yes"
            } else {
                "no"
            })
        }
        _ => None,
    }
}

/// What the agent's own transcript says, from the fields the client writes.
#[derive(Default)]
struct Seen {
    present: BTreeSet<String>,
    deferred: bool,
    called: bool,
    pending: bool,
    failed: bool,
    lost: bool,
}

fn from_transcript(path: &Path, kb: &[String]) -> Judged {
    let Ok(bytes) = std::fs::read(path) else {
        return Ok(("unknown", "its transcript cannot be read".to_owned()));
    };
    let mut seen = Seen::default();
    for raw in bytes.split_inclusive(|b| *b == b'\n') {
        if contains(raw, b"deferred_tools") {
            deferred_line(&mut seen, raw, kb)?;
        } else if contains(raw, b"\"tool_use\"")
            && (!seen.called || contains(raw, PREFIX.as_bytes()))
            && called_one(&mut seen, raw, kb)?
        {
            return Ok(("yes", "it has called one".to_owned()));
        }
    }
    Ok(conclude(&seen, kb))
}

fn conclude(seen: &Seen, kb: &[String]) -> (&'static str, String) {
    if kb.iter().any(|t| seen.present.contains(t)) {
        return ("yes", "its tools list one".to_owned());
    }
    if seen.pending {
        return (
            "unknown",
            "the ai-council server is still connecting".to_owned(),
        );
    }
    if seen.deferred && seen.called {
        let why = if seen.lost {
            "the ai-council server disconnected"
        } else if seen.failed {
            "the ai-council server failed to connect"
        } else {
            "none is among the tools it was given"
        };
        return ("no", format!("{why} (read from its transcript)"));
    }
    (
        "unknown",
        "its transcript does not list its tools".to_owned(),
    )
}

fn deferred_line(seen: &mut Seen, raw: &[u8], kb: &[String]) -> Result<(), &'static str> {
    let Some(record) = loads(raw) else {
        return Ok(());
    };
    let Some(attachment) = record.get("attachment").filter(|a| a.is_object()) else {
        return Ok(());
    };
    match attachment.get("type").and_then(Value::as_str) {
        Some("deferred_tools_delta") => delta(seen, attachment, kb),
        Some("deferred_tools_record") => {
            for entry in iterate(attachment.get("entries"))? {
                if entry.is_object() {
                    seen.present
                        .insert(entry.get("name").map_or_else(String::new, py_str));
                }
            }
            Ok(())
        }
        _ => Ok(()),
    }
}

fn delta(seen: &mut Seen, attachment: &Value, kb: &[String]) -> Result<(), &'static str> {
    seen.deferred = true;
    for key in ["addedNames", "readdedNames"] {
        seen.present
            .extend(iterate(attachment.get(key))?.iter().map(py_str));
    }
    let removed: BTreeSet<String> = iterate(attachment.get("removedNames"))?
        .iter()
        .map(py_str)
        .collect();
    seen.lost |= kb
        .iter()
        .any(|t| seen.present.contains(t) && removed.contains(t));
    seen.present.retain(|n| !removed.contains(n));
    let names_server = |s: &Value| s.to_string().contains(SERVER);
    seen.pending |= iterate(attachment.get("pendingMcpServers"))?
        .iter()
        .any(names_server);
    seen.failed |= iterate(attachment.get("failedMcpServers"))?
        .iter()
        .any(names_server);
    Ok(())
}

fn called_one(seen: &mut Seen, raw: &[u8], kb: &[String]) -> Result<bool, &'static str> {
    let Some(record) = loads(raw) else {
        return Ok(false);
    };
    if record.get("type").and_then(Value::as_str) != Some("assistant") {
        return Ok(false);
    }
    let message = record.get("message").filter(|m| truthy(Some(m)));
    let content = match message {
        None => None,
        Some(m) if m.is_object() => m.get("content"),
        Some(_) => return Err("AttributeError"),
    };
    for block in iterate(content)? {
        if block.is_object() && block.get("type").and_then(Value::as_str) == Some("tool_use") {
            seen.called = true;
            if kb.contains(&block.get("name").map_or_else(|| "None".to_owned(), py_str)) {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

/// `json.loads(raw)` that is an object; `None` for a line that does not parse or is not one.
fn loads(raw: &[u8]) -> Option<Value> {
    serde_json::from_slice::<Value>(raw.trim_ascii())
        .ok()
        .filter(Value::is_object)
}

/// What `for x in (value or [])` walks: an array's items, a string's characters, an object's keys;
/// `TypeError` for a truthy value Python cannot iterate.
fn iterate(value: Option<&Value>) -> Result<Vec<Value>, &'static str> {
    match value.filter(|v| truthy(Some(v))) {
        None => Ok(Vec::new()),
        Some(Value::Array(items)) => Ok(items.clone()),
        Some(Value::String(s)) => Ok(s.chars().map(|c| Value::String(c.to_string())).collect()),
        Some(Value::Object(o)) => Ok(o.keys().map(|k| Value::String(k.clone())).collect()),
        Some(_) => Err("TypeError"),
    }
}

/// `os.path.join(dir, name)` for a bare name.
fn join(dir: &str, name: &str) -> String {
    match dir {
        "" => name.to_owned(),
        d if d.ends_with('/') => format!("{d}{name}"),
        d => format!("{d}/{name}"),
    }
}
