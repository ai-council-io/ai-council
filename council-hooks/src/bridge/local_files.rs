//! Read the files a `store_knowledge_files` call names, where they lie, and refuse what may not leave
//! (ADR-225, HK-3.4).
//!
//! What it does not do, first. It assembles nothing: the text goes to mcp-server, which builds the
//! entry (`mcp_server.knowledge_files`). It does not know what a secret IS — its patterns know some
//! shapes of secrets: a key in a shape not listed below leaves the machine, and a value that only looks
//! like one is refused (the refusal names the file, the line and the pattern, so a person can tell
//! which). It writes nothing to disk: the text lives in this process for one call. It reads a path
//! once, so a file that changes between the read and the write is stored as it was read — its sha256
//! says which version. It does not consult the client's permission rules: a path a person denied to
//! the Read tool is read here all the same; what it refuses below is refused whoever asks.
//!
//! Its patterns are ASCII (`regex-lite`): `\b` and `\s` know no letter or space outside ASCII and
//! `(?i)` folds ASCII only, so a key glued to a Cyrillic word stands at a word boundary here — the
//! reader refuses and notes more for it, never less. `~user/...` is not expanded (that would need the
//! user database); such a path is refused as `not-a-file`.
//!
//! What it decides, in this order, for each path the call names:
//!
//! ```text
//! path       absolute, ~/..., or relative to the directory the client was started in
//! forbidden  ~/.ssh, ~/.claude, *.key, *.pem, .env and *.env, .netrc, .git/config, and any name
//!            containing "token" or "credential" unless its extension says it is code or prose
//!            (CODE_OR_PROSE) — on the path as asked AND as resolved
//! limits     a regular file, at most MAX_FILE_BYTES, and at most MAX_CALL_BYTES for the whole call
//! text       valid UTF-8 with no NUL byte; anything else is binary and refused
//! secrets    a confident pattern refuses the file; an uncertain one becomes a note beside it
//! ```
//!
//! The message as a whole is measured by the bridge once it is encoded (`refused_for_size`).

use std::fs::{self, File};
use std::io::Read;
use std::path::{Component, Path, PathBuf};
use std::sync::OnceLock;

use regex_lite::Regex;
use ring::digest;
use serde_json::{json, Map, Value};

/// Mirrors `ai_council_shared.mcp_config.KNOWLEDGE_FILES_TOOL` / `KNOWLEDGE_FILES_META`; the crate's
/// `tests/bridge.rs` holds the mirrors of this module equal to that file.
pub const KNOWLEDGE_FILES_TOOL: &str = "store_knowledge_files";
pub const KNOWLEDGE_FILES_META: &str = "ai-council/files";
/// Mirror `KNOWLEDGE_FILE_MAX_BYTES` and `KNOWLEDGE_FILES_CALL_MAX_BYTES`.
pub const MAX_FILE_BYTES: u64 = 8 * 1024 * 1024;
pub const MAX_CALL_BYTES: u64 = 16 * 1024 * 1024;
/// Mirrors `MCP_MAX_REQUEST_BODY_BYTES`: mcp-server's MCP SDK answers a larger body 413 before reading it.
pub const MAX_MESSAGE_BYTES: usize = 32 * 1024 * 1024;
/// At most this many uncertain notes per file; the count beyond is said in one more note.
const MAX_NOTES: usize = 20;
/// Links followed while resolving one path, as the kernel bounds them.
const MAX_LINKS: u8 = 40;

/// Extensions of code and prose: the name rule stands in for a reader's eye on a file that STORES a
/// token; a source file or a document named after tokens is what a reader would store, and a secret
/// inside it is the content scan's to find. A missing extension only makes such a file refused by name.
const CODE_OR_PROSE: &[&str] = &[
    ".py", ".java", ".kt", ".kts", ".scala", ".groovy", ".go", ".rs", ".ts", ".tsx", ".js", ".jsx",
    ".mjs", ".cjs", ".rb", ".php", ".cs", ".swift", ".c", ".h", ".cc", ".cpp", ".hpp", ".m", ".sh",
    ".bash", ".sql", ".proto", ".html", ".css", ".vue", ".svelte", ".md", ".rst", ".adoc",
    ".patch", ".diff",
];

const CONFIDENT: &[(&str, &str)] = &[
    ("anthropic-key", r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    ("private-key", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ("github-token", r"\bgh[pousr]_[A-Za-z0-9]{36,}"),
    ("ai-council-token", r"\baic_[A-Za-z0-9_\-]{40,}"),
    (
        "jwt",
        r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}",
    ),
];
const UNCERTAIN: &str = r#"(?i)\b(secret|password|passwd|pwd|token|api[_\-]?key|access[_\-]?key|private[_\-]?key|client[_\-]?secret)\b["']?\s*[:=]\s*["']([^"'\n]{4,})["']"#;

type Refusal = (String, String);

fn why(rule: &str, detail: impl Into<String>) -> Refusal {
    (rule.to_owned(), detail.into())
}

/// Where the call's paths are read from: the client's directory and the person's home.
pub struct Reader<'a> {
    pub session_dir: &'a Path,
    pub home: &'a Path,
}

/// Every path the call's `files` name, each once, in order — a diff names two.
pub fn wanted(arguments: &Value) -> Vec<String> {
    let mut paths: Vec<String> = Vec::new();
    let files = arguments.get("files").and_then(Value::as_array);
    for item in files.into_iter().flatten().filter_map(Value::as_object) {
        paths.push(text_at(item, "path"));
        if item.get("mode").and_then(Value::as_str) == Some("diff") {
            paths.push(text_at(item, "against"));
        }
    }
    let mut seen: Vec<String> = Vec::new();
    for path in paths {
        if !path.is_empty() && !seen.contains(&path) {
            seen.push(path);
        }
    }
    seen
}

fn text_at(item: &Map<String, Value>, key: &str) -> String {
    item.get(key)
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned()
}

impl Reader<'_> {
    /// `{path as the call named it: what the server is sent}` for every path the call names.
    pub fn read_for_call(&self, arguments: &Value) -> Map<String, Value> {
        let mut budget = MAX_CALL_BYTES;
        wanted(arguments)
            .into_iter()
            .map(|path| {
                let entry = self.one(&path, &mut budget);
                (path, entry)
            })
            .collect()
    }

    fn one(&self, path: &str, budget: &mut u64) -> Value {
        let asked = self.absolute(path);
        let shown = self.shown(&asked);
        let real = resolved(&asked, 0);
        let refusal = self
            .forbidden(&asked)
            .or_else(|| self.forbidden(&real))
            .or_else(|| not_readable(&real, *budget));
        if let Some(refusal) = refusal {
            return refused(&shown, refusal);
        }
        let data = match read_at_most(&real) {
            Ok(data) => data,
            Err(error) => return refused(&shown, why("unreadable", os_words(&error))),
        };
        *budget = budget.saturating_sub(data.len() as u64);
        match text_of(&data) {
            Ok(text) => checked(shown, text, &data),
            Err(refusal) => refused(&shown, refusal),
        }
    }

    fn absolute(&self, path: &str) -> PathBuf {
        let expanded = if path == "~" {
            self.home.to_path_buf()
        } else if let Some(rest) = path.strip_prefix("~/") {
            self.home.join(rest)
        } else {
            PathBuf::from(path)
        };
        normalized(&self.session_dir.join(expanded))
    }

    /// The path as the entries print it: from the home directory, `~/...`.
    fn shown(&self, path: &Path) -> String {
        match path.strip_prefix(self.home) {
            Ok(rest) if !rest.as_os_str().is_empty() => format!("~/{}", rest.display()),
            _ => path.display().to_string(),
        }
    }

    fn forbidden(&self, path: &Path) -> Option<Refusal> {
        for directory in [".ssh", ".claude"] {
            if path.starts_with(self.home.join(directory)) {
                return Some(why(
                    "forbidden-path",
                    format!("~/{directory} is never read"),
                ));
            }
        }
        let name = path
            .file_name()
            .map(|name| name.to_string_lossy().to_lowercase())
            .unwrap_or_default();
        forbidden_name(&name, path.ends_with(".git/config"))
    }
}

fn forbidden_name(name: &str, git_config: bool) -> Option<Refusal> {
    if name.ends_with(".key") || name.ends_with(".pem") {
        return Some(why("forbidden-name", "*.key and *.pem are never read"));
    }
    if name.ends_with(".env") || name == ".netrc" || name == "_netrc" {
        return Some(why(
            "forbidden-name",
            format!("{name} files are never read"),
        ));
    }
    if git_config {
        return Some(why("forbidden-name", ".git/config is never read"));
    }
    let named = name.contains("token") || name.contains("credential");
    if named && !CODE_OR_PROSE.contains(&extension(name)) {
        return Some(why(
            "forbidden-name",
            "a name containing 'token' or 'credential' is never read, unless it is code or prose",
        ));
    }
    None
}

/// The extension as `os.path.splitext` takes it: from the last dot, leading dots belonging to the name.
fn extension(name: &str) -> &str {
    let stem_start = name.len() - name.trim_start_matches('.').len();
    match name[stem_start..].rfind('.') {
        Some(dot) => &name[stem_start + dot..],
        None => "",
    }
}

/// `path` with `.` and `..` taken away by name, as `os.path.normpath` does.
fn normalized(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                if matches!(out.components().next_back(), Some(Component::Normal(_))) {
                    out.pop();
                } else if !out.has_root() {
                    out.push("..");
                }
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

/// Where `path` leads, as `os.path.realpath` says: the part that exists resolved, a link followed even
/// when what it names is missing, the rest kept as written.
fn resolved(path: &Path, links: u8) -> PathBuf {
    if let Ok(real) = fs::canonicalize(path) {
        return real;
    }
    let (Some(parent), Some(name)) = (path.parent(), path.file_name()) else {
        return path.to_path_buf();
    };
    let base = resolved(parent, links);
    let joined = base.join(name);
    match fs::read_link(&joined) {
        Ok(target) if links < MAX_LINKS => resolved(&normalized(&base.join(target)), links + 1),
        _ => joined,
    }
}

fn not_readable(real: &Path, budget: u64) -> Option<Refusal> {
    let size = match fs::metadata(real) {
        Ok(meta) if meta.is_file() => meta.len(),
        _ => return Some(why("not-a-file", "there is no regular file there")),
    };
    if size > MAX_FILE_BYTES {
        let detail = format!("{size} bytes, over the limit of {MAX_FILE_BYTES} per file");
        return Some(why("file-limit", detail));
    }
    if size > budget {
        let detail = format!(
            "the call's files pass {MAX_CALL_BYTES} bytes here: split them over several calls"
        );
        return Some(why("call-limit", detail));
    }
    None
}

fn read_at_most(real: &Path) -> std::io::Result<Vec<u8>> {
    let mut data = Vec::new();
    File::open(real)?
        .take(MAX_FILE_BYTES + 1)
        .read_to_end(&mut data)?;
    Ok(data)
}

/// The system's own words for a failed read, as Python's `strerror` gives them: no "(os error N)".
fn os_words(error: &std::io::Error) -> String {
    let words = error.to_string();
    match words.find(" (os error ") {
        Some(cut) => words[..cut].to_owned(),
        None => words,
    }
}

fn text_of(data: &[u8]) -> Result<&str, Refusal> {
    if let Some(nul) = data.iter().position(|byte| *byte == 0) {
        return Err(why("binary", format!("a NUL byte at offset {nul}")));
    }
    std::str::from_utf8(data).map_err(|error| {
        why(
            "binary",
            format!("not UTF-8 at byte {}", error.valid_up_to()),
        )
    })
}

fn checked(shown: String, text: &str, data: &[u8]) -> Value {
    if let Some((name, line)) = confident_secret(text) {
        return refused(
            &shown,
            why(&format!("secret:{name}"), format!("line {line}")),
        );
    }
    let sha = hex(digest::digest(&digest::SHA256, data).as_ref());
    json!({"shown": shown, "text": text, "sha256": sha, "bytes": data.len(), "notes": uncertain(text)})
}

fn refused(shown: &str, (rule, detail): Refusal) -> Value {
    json!({"shown": shown, "refused": {"rule": rule, "detail": detail}})
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn line_of(text: &str, offset: usize) -> usize {
    text.as_bytes()[..offset]
        .iter()
        .filter(|byte| **byte == b'\n')
        .count()
        + 1
}

fn confident_secret(text: &str) -> Option<(&'static str, usize)> {
    static PATTERNS: OnceLock<Vec<(&'static str, Regex)>> = OnceLock::new();
    let patterns = PATTERNS.get_or_init(|| {
        CONFIDENT
            .iter()
            .map(|(name, pattern)| (*name, Regex::new(pattern).expect("the pattern compiles")))
            .collect()
    });
    patterns.iter().find_map(|(name, pattern)| {
        pattern
            .find(text)
            .map(|found| (*name, line_of(text, found.start())))
    })
}

fn uncertain(text: &str) -> Vec<Value> {
    static PATTERN: OnceLock<Regex> = OnceLock::new();
    let pattern = PATTERN.get_or_init(|| Regex::new(UNCERTAIN).expect("the pattern compiles"));
    let found: Vec<_> = pattern.captures_iter(text).collect();
    let mut notes: Vec<Value> = found
        .iter()
        .take(MAX_NOTES)
        .map(|captures| {
            let value = &captures[2];
            json!({
                "line": line_of(text, captures.get(0).map_or(0, |whole| whole.start())),
                "pattern": format!("assignment:{}", captures[1].to_lowercase()),
                "length": value.chars().count(),
                "starts": value.chars().take(2).collect::<String>(),
            })
        })
        .collect();
    if found.len() > MAX_NOTES {
        let more = format!("{} more assignments", found.len() - MAX_NOTES);
        notes.push(json!({"line": 0, "pattern": more, "length": 0, "starts": ""}));
    }
    notes
}

/// `sent` with every file it would carry refused: the call is `size` bytes once encoded, too large to send.
pub fn refused_for_size(sent: &mut Map<String, Value>, size: usize) {
    let detail = format!(
        "the call is {size} bytes once encoded as JSON, over the {MAX_MESSAGE_BYTES} the server \
         accepts: split the files over several calls"
    );
    for entry in sent.values_mut() {
        if entry.get("refused").is_some() {
            continue;
        }
        let shown = entry.get("shown").and_then(Value::as_str).unwrap_or("");
        *entry = refused(shown, why("message-limit", detail.clone()));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_extension_is_split_as_python_splits_it() {
        for (name, ext) in [
            ("a.py", ".py"),
            (".env", ""),
            ("..x", ""),
            ("a.tar.gz", ".gz"),
            ("token.", "."),
            ("token", ""),
        ] {
            assert_eq!(extension(name), ext, "{name}");
        }
    }

    #[test]
    fn a_path_is_normalised_by_name() {
        for (path, want) in [("/a/./b/../c", "/a/c"), ("/../a", "/a"), ("/a//b/", "/a/b")] {
            assert_eq!(normalized(Path::new(path)), PathBuf::from(want), "{path}");
        }
    }
}
