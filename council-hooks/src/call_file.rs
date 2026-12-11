//! The file a tool call is about, as `context.sh` reads it: the call's own `file_path` (or `path`)
//! when it names one, else the first real file inside the project that a shell command names. The
//! command is read the way the shell reads it — a quoted argument is ONE word — by a port of
//! Python's `shlex` (posix, punctuation characters, no comments), the reader the bash hook used.
//!
//! Existence IS the filter: guessing which argument of an arbitrary command is a path is
//! open-ended, while asking the filesystem cannot be fooled by an option that looks like a name. A
//! relative name counts only when the command's text settles where it is read from (`cd` rules of
//! `written::command_directory`).
//!
//! What it does not do: read a file the command builds at run time (`cat "$F"`); find a file
//! outside the project; split on the wider set of line breaks Python's `splitlines` knows beyond
//! `\n`, `\r` and `\r\n`.

use std::path::{Path, PathBuf};

use serde_json::Value;

use crate::env::Env;
use crate::json::field;
use crate::written::normal_path;

const PUNCTUATION: &str = "();<>|&";
const WORDS_LIMIT: usize = 200;
const SEPARATORS: [&str; 11] = [
    ";", "&", "|", "&&", "||", "(", ")", "{", "then", "do", "else",
];

/// The file of the call in `payload`, or "" — `root` is the project, `cwd` where the hook runs.
pub fn of_call(payload: &str, env: &Env, cwd: &Path) -> String {
    let Ok(Value::Object(data)) = serde_json::from_str::<Value>(payload) else {
        return String::new();
    };
    let input = data.get("tool_input").cloned().unwrap_or(Value::Null);
    if !input.is_object() && !input.is_null() {
        return String::new();
    }
    let direct = field(&input, "file_path");
    let direct = if input.get("file_path").is_some() {
        direct
    } else {
        field(&input, "path")
    };
    if !direct.is_empty() {
        return direct;
    }
    of_command(
        &field(&input, "command"),
        &field(&Value::Object(data.clone()), "cwd"),
        env,
        cwd,
    )
}

/// The first real project file the shell `command` names: relative names are read from where the
/// command's text settles (`call_cwd`, the call's directory, else `cwd`, the process's); the project
/// is `CLAUDE_PROJECT_DIR`, else where the session runs — the payload's `cwd`, which every agent
/// with a shell tool sends (Codex sets no `CLAUDE_PROJECT_DIR`) — else `cwd`.
pub fn of_command(command: &str, call_cwd: &str, env: &Env, cwd: &Path) -> String {
    let start = Some(call_cwd)
        .filter(|dir| !dir.is_empty())
        .map_or_else(|| cwd.display().to_string(), str::to_owned);
    let root = env
        .get("CLAUDE_PROJECT_DIR")
        .filter(|dir| !dir.is_empty())
        .map_or_else(|| PathBuf::from(&start), PathBuf::from);
    from_command(command, &start, &real(&root), env.home().unwrap_or(""))
}

/// The first real file inside `root` the command names.
fn from_command(command: &str, start: &str, root: &Path, home: &str) -> String {
    let directory = working_directory(command, start, home);
    for token in candidates(command) {
        if token.is_empty() || token.starts_with('-') || token.contains("/.git/") {
            continue;
        }
        let absolute = token.starts_with('/');
        let joined = match (&directory, absolute) {
            (_, true) => PathBuf::from(&token),
            (Some(dir), false) => Path::new(dir).join(&token),
            (None, false) => continue,
        };
        if token.contains('\0') {
            continue;
        }
        let Ok(path) = joined.canonicalize() else {
            continue;
        };
        if !path.is_file() {
            continue;
        }
        if path == root || path.starts_with(root) {
            return path.display().to_string();
        }
    }
    String::new()
}

/// `os.path.realpath`: resolved where the path exists, made plain where it does not.
fn real(path: &Path) -> PathBuf {
    path.canonicalize()
        .unwrap_or_else(|_| PathBuf::from(normal_path(&path.display().to_string())))
}

/// Each word; an option value split on `=` and `,`; and, inside a word, its path-shaped parts.
fn candidates(command: &str) -> Vec<String> {
    let mut out = Vec::new();
    for word in words(command).into_iter().take(WORDS_LIMIT) {
        out.push(word.clone());
        if word.contains('=') || word.contains(',') {
            out.extend(word.split(['=', ',']).map(str::to_owned));
        }
        for part in split_loose(&word) {
            if part.contains('/') && part != word {
                out.push(part);
            }
        }
    }
    out
}

/// `_SPLIT.split`: on runs of whitespace and `;|&<>()'"\`=,` — empty pieces kept, as `re.split`.
fn split_loose(text: &str) -> Vec<String> {
    let mut out = vec![String::new()];
    let mut in_run = false;
    for ch in text.chars() {
        if ch.is_whitespace() || ";|&<>()'\"`=,".contains(ch) {
            if !in_run {
                out.push(String::new());
                in_run = true;
            }
        } else {
            in_run = false;
            out.last_mut().expect("never empty").push(ch);
        }
    }
    out
}

/// The shell's words of `command`; an unbalanced quote falls back to the loose cut.
fn words(command: &str) -> Vec<String> {
    Lexer::new(command)
        .all()
        .unwrap_or_else(|| split_loose(command))
}

/// Where the command reads relative names from, or None when its text does not settle that.
fn working_directory(command: &str, start: &str, home: &str) -> Option<String> {
    let mut named: Option<String> = None;
    for line in lines(command) {
        settle_line(line, home, &mut named)?;
    }
    Some(match named {
        None => start.to_owned(),
        Some(dir) if dir.starts_with('/') => dir,
        Some(dir) if start.ends_with('/') || start.is_empty() => format!("{start}{dir}"),
        Some(dir) => format!("{start}/{dir}"),
    })
}

/// The directory one line's `cd` names into `named`; None when the line leaves it unsettled.
fn settle_line(line: &str, home: &str, named: &mut Option<String>) -> Option<()> {
    let (mut at_start, mut waiting) = (true, false);
    for word in words(line) {
        if waiting {
            waiting = false;
            let unsettled = word.starts_with('-')
                || word.contains(['$', '`'])
                || SEPARATORS.contains(&word.as_str());
            let target = expand_user(&word, home);
            if unsettled || named.as_ref().is_some_and(|n| *n != target) {
                return None;
            }
            *named = Some(target);
        } else if SEPARATORS.contains(&word.as_str()) {
            at_start = true;
            continue;
        } else if at_start && (word == "cd" || word == "pushd") {
            waiting = true;
        } else if at_start && word == "popd" {
            return None;
        }
        at_start = false;
    }
    (!waiting).then_some(())
}

/// `str.splitlines` for `\n`, `\r` and `\r\n`.
fn lines(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut rest = text;
    while !rest.is_empty() {
        let Some(at) = rest.find(['\n', '\r']) else {
            out.push(rest);
            break;
        };
        out.push(&rest[..at]);
        let skip = if rest[at..].starts_with("\r\n") { 2 } else { 1 };
        rest = &rest[at + skip..];
    }
    out
}

/// `os.path.expanduser` for `~` and `~/…`; `~user` is left alone.
fn expand_user(word: &str, home: &str) -> String {
    if word == "~" {
        return home.to_owned();
    }
    match word.strip_prefix("~/") {
        Some(rest) if !home.is_empty() => format!("{}/{rest}", home.trim_end_matches('/')),
        _ => word.to_owned(),
    }
}

/// Python's `shlex.shlex(posix=True, punctuation_chars=True)` with `whitespace_split` and no
/// comment characters: its state machine, state for state.
struct Lexer {
    chars: Vec<char>,
    at: usize,
    pushback: Vec<char>,
}

#[derive(Clone, Copy, PartialEq)]
enum State {
    Space,
    Word,
    Punct,
    Quote(char),
    Escape(char),
}

impl Lexer {
    fn new(text: &str) -> Self {
        Self {
            chars: text.chars().collect(),
            at: 0,
            pushback: Vec::new(),
        }
    }

    fn next_char(&mut self) -> Option<char> {
        if let Some(ch) = self.pushback.pop() {
            return Some(ch);
        }
        let ch = self.chars.get(self.at).copied();
        self.at += 1;
        ch
    }

    /// Every token, or None where Python raises (an unclosed quote, a trailing escape).
    fn all(mut self) -> Option<Vec<String>> {
        let mut out = Vec::new();
        while let Some(token) = self.token()? {
            out.push(token);
        }
        Some(out)
    }

    /// The next token; `Ok(None)` at the end; the outer None where Python raises.
    fn token(&mut self) -> Option<Option<String>> {
        let (mut state, mut token, mut quoted) = (State::Space, String::new(), false);
        loop {
            let next = self.next_char();
            match self.step(state, next, &mut token, &mut quoted)? {
                Step::Go(s) => state = s,
                Step::Done => break,
            }
        }
        Some((quoted || !token.is_empty()).then_some(token))
    }

    fn step(
        &mut self,
        state: State,
        next: Option<char>,
        token: &mut String,
        quoted: &mut bool,
    ) -> Option<Step> {
        Some(match state {
            State::Space => space(next, token, quoted),
            State::Quote(q) => {
                *quoted = true;
                let ch = next?;
                if ch == q {
                    Step::Go(State::Word)
                } else if ch == '\\' && q == '"' {
                    Step::Go(State::Escape(q))
                } else {
                    token.push(ch);
                    Step::Go(state)
                }
            }
            State::Escape(back) => {
                let ch = next?;
                if matches!(back, '"' | '\'') && ch != '\\' && ch != back {
                    token.push('\\');
                }
                token.push(ch);
                Step::Go(if back == 'a' {
                    State::Word
                } else {
                    State::Quote(back)
                })
            }
            State::Word | State::Punct => self.in_word(state, next, token, quoted),
        })
    }

    fn in_word(
        &mut self,
        state: State,
        next: Option<char>,
        token: &mut String,
        quoted: &mut bool,
    ) -> Step {
        let Some(ch) = next else {
            return Step::Done;
        };
        if is_space(ch) {
            return if token.is_empty() && !*quoted {
                Step::Go(State::Space)
            } else {
                Step::Done
            };
        }
        if state == State::Punct {
            return self.punct(ch, token);
        }
        if ch == '\'' || ch == '"' {
            return Step::Go(State::Quote(ch));
        }
        if ch == '\\' {
            return Step::Go(State::Escape('a'));
        }
        if !PUNCTUATION.contains(ch) {
            token.push(ch);
            return Step::Go(state);
        }
        self.pushback.push(ch);
        if token.is_empty() && !*quoted {
            Step::Go(State::Space)
        } else {
            Step::Done
        }
    }
}

impl Lexer {
    /// A run of punctuation goes on; anything else ends it and is read again.
    fn punct(&mut self, ch: char, token: &mut String) -> Step {
        if PUNCTUATION.contains(ch) {
            token.push(ch);
            return Step::Go(State::Punct);
        }
        self.pushback.push(ch);
        Step::Done
    }
}

enum Step {
    Go(State),
    Done,
}

fn space(next: Option<char>, token: &mut String, quoted: &mut bool) -> Step {
    let Some(ch) = next else {
        return Step::Done;
    };
    if is_space(ch) {
        return if token.is_empty() && !*quoted {
            Step::Go(State::Space)
        } else {
            Step::Done
        };
    }
    match ch {
        '\\' => Step::Go(State::Escape('a')),
        '\'' | '"' => Step::Go(State::Quote(ch)),
        _ if PUNCTUATION.contains(ch) => {
            token.push(ch);
            Step::Go(State::Punct)
        }
        _ => {
            token.push(ch);
            Step::Go(State::Word)
        }
    }
}

/// shlex's `whitespace`: space, tab, carriage return, line feed.
fn is_space(ch: char) -> bool {
    matches!(ch, ' ' | '\t' | '\r' | '\n')
}
