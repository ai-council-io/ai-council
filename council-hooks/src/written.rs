//! Which files a shell command wrote, read out of its text — `written_paths.sh` (AF-331), rule for
//! rule, so the session's file events and the citations drawn from them do not move with the port.
//!
//! `shell_code` cuts what the shell never reads as code — heredoc bodies and the lines inside an open
//! quote — and masks `> | ; &` inside quotes, so prose and SQL are not read as redirects.
//! `written_paths` takes the targets of `>`/`>>`, `tee`, `sed -i`, `Path(…).write_text` and
//! `open(…, 'w')`, each once, never a device or a `$variable`. `command_directory` is where the
//! command writes — the `cd`/`pushd` it starts with — or None when its text cannot say.
//! `written_files` joins the two, and names a file only if it is there: the hook runs after the
//! command.
//!
//! What it does not do: run the shell — a path built by a variable, a glob, a `cd` into a variable
//! or `cd -` names nothing; tell a write before a `cd` in the same command from one after it. The
//! command's words are split on whitespace and not globbed, where bash's own unquoted loop would
//! glob a word against the hook's directory.

use std::path::Path;

use regex_lite::Regex;

const MASK_GT: char = '\u{1}';
const MASK_PIPE: char = '\u{2}';
const MASK_SEMI: char = '\u{3}';
const MASK_AMP: char = '\u{4}';

/// `_telemetry_mask_quoted`: one line with `> | ; &` inside quotes masked; a backslash outside
/// single quotes takes the next character with it.
fn mask_quoted(line: &str) -> String {
    let chars: Vec<char> = line.chars().collect();
    let (mut out, mut quote, mut i) = (String::new(), None::<char>, 0);
    while i < chars.len() {
        let ch = chars[i];
        if ch == '\\' && quote != Some('\'') {
            out.push(ch);
            if let Some(next) = chars.get(i + 1) {
                out.push(*next);
            }
            i += 2;
            continue;
        }
        let inside = match quote {
            None => {
                if ch == '\'' || ch == '"' {
                    quote = Some(ch);
                }
                false
            }
            Some(q) if ch == q => {
                quote = None;
                false
            }
            Some(_) => true,
        };
        out.push(if inside { masked(ch) } else { ch });
        i += 1;
    }
    out
}

fn masked(ch: char) -> char {
    match ch {
        '>' => MASK_GT,
        '|' => MASK_PIPE,
        ';' => MASK_SEMI,
        '&' => MASK_AMP,
        _ => ch,
    }
}

fn unmasked(text: &str) -> String {
    text.replace(MASK_GT, ">")
        .replace(MASK_PIPE, "|")
        .replace(MASK_SEMI, ";")
        .replace(MASK_AMP, "&")
}

/// `_telemetry_open_quote`: the quote a line leaves open, if any.
fn open_quote(line: &str) -> Option<char> {
    let chars: Vec<char> = line.chars().collect();
    let (mut quote, mut i) = (None::<char>, 0);
    while i < chars.len() {
        let ch = chars[i];
        if ch == '\\' && quote != Some('\'') {
            i += 2;
            continue;
        }
        match quote {
            None if ch == '\'' || ch == '"' => quote = Some(ch),
            Some(q) if ch == q => quote = None,
            _ => {}
        }
        i += 1;
    }
    quote
}

/// The heredoc a line opens, as bash's three `=~` tests find it, first that matches.
fn heredoc_tag(line: &str) -> Option<String> {
    let forms = [
        r#"<<-?[[:space:]]*'([A-Za-z_][A-Za-z0-9_]*)'"#,
        r#"<<-?[[:space:]]*"([A-Za-z_][A-Za-z0-9_]*)""#,
        r"<<-?[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)",
    ];
    forms.iter().find_map(|form| {
        let found = Regex::new(form).ok()?.captures(line)?;
        found.get(1).map(|m| m.as_str().to_owned())
    })
}

/// What the shell reads as code: heredoc bodies and lines inside an open quote cut, quotes masked.
pub fn shell_code(command: &str) -> String {
    let (mut out, mut tag, mut quote) = (String::new(), None::<String>, None::<char>);
    for raw in command.split('\n') {
        let mut line = raw;
        if let Some(q) = quote {
            let Some(at) = line.find(q) else {
                continue;
            };
            quote = None;
            line = &line[at + q.len_utf8()..];
        }
        if let Some(t) = &tag {
            if line == t || line.trim_start() == t {
                tag = None;
            }
            continue;
        }
        if let Some(found) = heredoc_tag(line) {
            tag = Some(found);
        }
        out.push_str(&mask_quoted(line));
        out.push('\n');
        quote = open_quote(line);
    }
    out.trim_end_matches('\n').to_owned()
}

/// The target a word redirects to: `>f`, `>>f`, or the word after a bare `>` / `>>`.
fn redirect_target(word: &str, prev: &str) -> String {
    if let Some(rest) = word.strip_prefix('>') {
        return rest.strip_prefix('>').unwrap_or(rest).to_owned();
    }
    if prev == ">" || prev == ">>" {
        word.to_owned()
    } else {
        String::new()
    }
}

/// `${target%%;*}` and its siblings: the target up to the first `; & | )`.
fn cut_at_separator(target: &str) -> &str {
    target
        .find([';', '&', '|', ')'])
        .map_or(target, |at| &target[..at])
}

fn redirects(code: &str, found: &mut Vec<String>) {
    let mut prev = String::new();
    for word in code.split([' ', '\t', '\n']).filter(|w| !w.is_empty()) {
        let target = redirect_target(word, &prev);
        prev = word.to_owned();
        let target = cut_at_separator(&target);
        if target.is_empty() || target.starts_with('&') || target.starts_with("/dev/") {
            continue;
        }
        found.push(target.to_owned());
    }
}

/// Every match of `form` in `text`, taking group `group`, the way bash's `while [[ =~ ]]` loop
/// walks: after each match the text is cut after the first `cut` it holds.
fn walk(text: &str, form: &str, group: usize, cut: &str) -> Vec<String> {
    let Ok(re) = Regex::new(form) else {
        return Vec::new();
    };
    let (mut rest, mut hits) = (text, Vec::new());
    while let Some(found) = re.captures(rest) {
        hits.extend(found.get(group).map(|m| m.as_str().to_owned()));
        let Some(at) = rest.find(cut) else {
            break;
        };
        rest = &rest[at + cut.len()..];
    }
    hits
}

fn tools(code: &str, command: &str, found: &mut Vec<String>) {
    let sep = "[^[:space:];|&)]";
    let tee = format!("(^|[|[:space:]])tee[[:space:]]+(-a[[:space:]]+)?({sep}+)");
    for target in walk(code, &tee, 3, "tee") {
        if !target.starts_with('-') && !target.starts_with("/dev/") {
            found.push(target);
        }
    }
    let sed = format!("sed[[:space:]]+-i[^;|&\\n]*[[:blank:]]({sep}+)");
    found.extend(walk(code, &sed, 1, "sed"));
    let write_text = r#"Path\((["'])([^"']+)(["'])\)\.write_text"#;
    found.extend(walk(command, write_text, 2, "write_text"));
    let open = r#"open\((["'])([^"']+)(["'])[[:space:]]*,[[:space:]]*(["'])w"#;
    found.extend(walk(command, open, 2, "open("));
}

/// One quote of each kind off the ends, as `${path%\"}; ${path#\"}; ${path%\'}; ${path#\'}`.
fn unquoted(path: &str) -> &str {
    let path = path.strip_suffix('"').unwrap_or(path);
    let path = path.strip_prefix('"').unwrap_or(path);
    let path = path.strip_suffix('\'').unwrap_or(path);
    path.strip_prefix('\'').unwrap_or(path)
}

/// The paths a command writes, as its text spells them, each once, in order.
pub fn written_paths(command: &str) -> Vec<String> {
    if command.is_empty() {
        return Vec::new();
    }
    let code = shell_code(command);
    let mut found = Vec::new();
    redirects(&code, &mut found);
    tools(&code, command, &mut found);
    let mut seen: Vec<String> = Vec::new();
    for path in found {
        let path = unmasked(&path);
        let path = unquoted(&path);
        if path.is_empty() || path.starts_with('$') || seen.iter().any(|s| s == path) {
            continue;
        }
        seen.push(path.to_owned());
    }
    seen
}

/// `line` with `; ( ) | &` set apart by spaces, split on whitespace.
fn words_of(line: &str) -> Vec<String> {
    let mut spaced = line.to_owned();
    for sep in [";", "(", ")", "|", "&"] {
        spaced = spaced.replace(sep, &format!(" {sep} "));
    }
    spaced.split_whitespace().map(str::to_owned).collect()
}

/// What `_telemetry_command_directory` reads: the one directory every `cd`/`pushd` at the start of
/// a command names, or that it cannot tell.
struct Moves<'a> {
    home: &'a str,
    named: Option<String>,
    settled: bool,
}

impl Moves<'_> {
    fn to(&mut self, word: &str) {
        let target = unquoted(word);
        let unreadable = matches!(target, "" | ";" | "|" | "&" | "(" | ")")
            || target.starts_with('-')
            || target.contains('$')
            || target.contains('`');
        if unreadable {
            self.settled = false;
            return;
        }
        let target = match target {
            "~" => self.home.to_owned(),
            t => t
                .strip_prefix("~/")
                .map_or_else(|| t.to_owned(), |rest| format!("{}/{rest}", self.home)),
        };
        match &self.named {
            None => self.named = Some(target),
            Some(named) if *named != target => self.settled = false,
            Some(_) => {}
        }
    }

    fn read_line(&mut self, line: &str) {
        let (mut at_start, mut waiting) = (true, false);
        for word in words_of(line) {
            if waiting {
                waiting = false;
                self.to(&word);
                continue;
            }
            match word.as_str() {
                ";" | "|" | "&" | "(" | "{" | "then" | "do" | "else" => {
                    at_start = true;
                    continue;
                }
                "cd" | "pushd" if at_start => waiting = true,
                "popd" if at_start => self.settled = false,
                _ => {}
            }
            at_start = false;
        }
        if waiting {
            self.settled = false;
        }
    }
}

/// Where the command writes, from `start`: None when its text names no one place.
pub fn command_directory(code: &str, start: &str, home: &str) -> Option<String> {
    let mut moves = Moves {
        home,
        named: None,
        settled: true,
    };
    for line in code.split('\n') {
        moves.read_line(line);
    }
    if !moves.settled {
        return None;
    }
    Some(match moves.named {
        None => start.to_owned(),
        Some(named) if named.starts_with('/') => named,
        Some(named) => {
            let bare = named.strip_suffix('/').unwrap_or(&named);
            if start.ends_with(&format!("/{bare}")) {
                start.to_owned()
            } else {
                format!("{start}/{named}")
            }
        }
    })
}

/// `_telemetry_normal_path`: absolute, without `.`, `..` and empty segments.
pub fn normal_path(path: &str) -> String {
    let mut kept: Vec<&str> = Vec::new();
    for part in path.split('/') {
        match part {
            "" | "." => {}
            ".." => {
                kept.pop();
            }
            _ => kept.push(part),
        }
    }
    format!("/{}", kept.join("/"))
}

/// The files a command wrote that are there now, absolute, from where it wrote.
pub fn written_files(command: &str, start: &str, home: &str) -> Vec<String> {
    if command.is_empty() {
        return Vec::new();
    }
    let directory = command_directory(&shell_code(command), start, home);
    written_paths(command)
        .into_iter()
        .filter_map(|path| {
            let file = if path.starts_with('/') {
                path
            } else if let Some(rest) = path.strip_prefix("~/") {
                format!("{home}/{rest}")
            } else {
                format!("{}/{path}", directory.as_deref()?)
            };
            let file = normal_path(&file);
            Path::new(&file).exists().then_some(file)
        })
        .collect()
}

/// `written-paths [--files <start> | --directory <start>]`, the command on stdin: what it writes as
/// its text spells it, the files it wrote that are there, or the directory it writes in — one per
/// line. The tests of the extraction ask through this.
pub fn command(env: &crate::env::Env, args: &[String]) -> i32 {
    let mut command = String::new();
    if std::io::Read::read_to_string(&mut std::io::stdin(), &mut command).is_err() {
        return 1;
    }
    let home = env.get("HOME").unwrap_or("").to_owned();
    let lines = match args {
        [] => written_paths(&command),
        [flag, start] if flag == "--files" => written_files(&command, start, &home),
        [flag, start] if flag == "--directory" => {
            let code = shell_code(&command);
            command_directory(&code, start, &home).into_iter().collect()
        }
        _ => {
            eprintln!("usage: council-hooks written-paths [--files <start> | --directory <start>] < command");
            return 2;
        }
    };
    for line in lines {
        println!("{line}");
    }
    0
}
