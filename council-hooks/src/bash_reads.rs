//! Does a shell command read the PROJECT's content? `kb-gate.sh`'s `_bash_reads` (HEAD, its
//! embedded Python) ported rule for rule (HK-3.2): split the command at its real separators
//! outside quotes, unwrap the prefixes in front of the real command, and ask of each segment
//! whether it reads something inside the project — the grep family, sed and awk, the printers,
//! the tree walkers, and the `git` subcommands that print files. A segment after a pipe with no
//! file operand filters another command's output and reads nothing.
//!
//! What it does not do — it is a guardrail, not a sandbox: judge a `$VAR`, a backquote or `~`
//! (unknowable here, so not the project's) unless a `for … in <project glob>` in the same command
//! binds it; see `python3 -c "print(open(...).read())"`; expand anything. The cases each rule
//! closes are in the bash hook's comments and in `knowledge/changelog/4e9e589a51a24b88869cee0d9143ddf2`.

const GREPS: [&str; 6] = ["grep", "egrep", "fgrep", "rg", "ag", "ack"];
const SCRIPTED: [&str; 2] = ["sed", "awk"];
const PRINTERS: [&str; 8] = [
    "cat", "bat", "head", "tail", "less", "more", "nl", "strings",
];
const WALKERS: [&str; 3] = ["find", "fd", "tree"];
const UNWRAP: [&str; 15] = [
    "sudo", "time", "timeout", "env", "command", "nohup", "xargs", "then", "do", "else", "elif",
    "{", "(", "!", "exec",
];
const SEPARATORS: [&str; 6] = ["&&", "||", ";", "|", "\n", "\r"];

/// What a command reads of the project: `None` when it reads nothing; else, in command order,
/// `+<operand>` per project operand or `*` for a read that names none (the project itself).
pub fn reads(command: &str, project: &str) -> Option<Vec<String>> {
    let judge = Judge {
        project: project.trim_end_matches('/'),
        loop_vars: loop_vars(command, project),
    };
    let parts = segments_of(command);
    let (mut piped, mut found, mut any) = (false, Vec::new(), false);
    for (index, part) in parts.iter().enumerate() {
        if index % 2 == 1 {
            piped = part == "|";
            continue;
        }
        if part.trim().is_empty() || !judge.reads_project(part, piped) {
            continue;
        }
        any = true;
        let named = judge.project_operands(part);
        if named.is_empty() {
            found.push("*".to_owned());
        }
        found.extend(named.into_iter().map(|arg| format!("+{arg}")));
    }
    any.then_some(found)
}

struct Judge<'a> {
    project: &'a str,
    loop_vars: Vec<String>,
}

impl Judge<'_> {
    /// Does this argument point at something in the project tree?
    fn inside_project(&self, arg: &str) -> bool {
        inside(arg, self.project, &self.loop_vars)
    }

    fn reads_project(&self, segment: &str, piped: bool) -> bool {
        let (Some(head), args) = head_and_args(words_of(segment)) else {
            return false;
        };
        let bare: Vec<&String> = args.iter().filter(|a| !a.starts_with('-')).collect();
        if head == "git" {
            return git_prints(&bare, &args);
        }
        if WALKERS.contains(&head.as_str()) {
            let paths: Vec<&&String> = bare
                .iter()
                .filter(|a| a.starts_with('.') || a.starts_with('/') || a.contains('/'))
                .collect();
            return paths.is_empty() || paths.iter().any(|p| self.inside_project(p));
        }
        let greps = GREPS.contains(&head.as_str()) || SCRIPTED.contains(&head.as_str());
        if !greps && !PRINTERS.contains(&head.as_str()) {
            return false;
        }
        let files: Vec<&&String> = if greps {
            bare.iter().skip(1).collect()
        } else {
            bare.iter().filter(|a| !is_digits(a)).collect()
        };
        if files.is_empty() {
            return !piped && GREPS.contains(&head.as_str());
        }
        files.iter().any(|f| self.inside_project(f))
    }

    /// Every operand of the segment that could be a project path, in order (it over-reports).
    fn project_operands(&self, segment: &str) -> Vec<String> {
        let (head, args) = head_and_args(words_of(segment));
        let bare: Vec<String> = args
            .into_iter()
            .filter(|a| !a.starts_with('-') && !is_digits(a))
            .collect();
        let skip = usize::from(
            head.as_deref()
                .is_some_and(|h| GREPS.contains(&h) || SCRIPTED.contains(&h)),
        );
        bare.into_iter()
            .skip(skip)
            .filter(|arg| self.inside_project(arg))
            .collect()
    }
}

fn inside(arg: &str, project: &str, loop_vars: &[String]) -> bool {
    if arg.starts_with('-') {
        return false;
    }
    if loop_vars.iter().any(|v| v == arg) {
        return true;
    }
    if arg.contains('$') || arg.contains('`') || arg.starts_with('~') {
        return false;
    }
    if arg.starts_with('/') {
        return !project.is_empty() && (arg == project || arg.starts_with(&format!("{project}/")));
    }
    true
}

/// `git grep`, `git blame`, `git show <ref>:<path>`, `git log -p` print files; the rest is history.
fn git_prints(bare: &[&String], args: &[String]) -> bool {
    match bare.first().map(|s| s.as_str()) {
        Some("grep" | "blame") => true,
        Some("show") => bare[1..].iter().any(|a| a.contains(':')),
        Some("log") => args.iter().any(|a| a == "-p" || a == "--patch"),
        _ => false,
    }
}

/// Python's `str.isdigit` on the words a command holds.
fn is_digits(word: &str) -> bool {
    !word.is_empty() && word.chars().all(|c| c.is_ascii_digit())
}

/// The real command and its arguments, past `sudo`, `timeout 30`, `xargs -0`, `do` and the like.
fn head_and_args(words: Vec<String>) -> (Option<String>, Vec<String>) {
    for (i, word) in words.iter().enumerate() {
        let name = word.rsplit('/').next().unwrap_or(word);
        if UNWRAP.contains(&name) || name.starts_with('-') || is_digits(name) {
            continue;
        }
        return (Some(name.to_owned()), words[i + 1..].to_vec());
    }
    (None, Vec::new())
}

/// `for <name> in <words>`, the bound name counted as the project's when any word is.
fn loop_vars(command: &str, project: &str) -> Vec<String> {
    let pattern =
        regex_lite::Regex::new(r"\bfor\s+(\w+)\s+in\s+([^;\n]+)").expect("the pattern compiles");
    let mut vars = Vec::new();
    for caps in pattern.captures_iter(command) {
        let (name, operands) = (&caps[1], &caps[2]);
        if words_of(operands)
            .iter()
            .any(|word| inside(word, project, &[]))
        {
            vars.extend([
                format!("${name}"),
                format!("${{{name}}}"),
                format!("\"${name}\""),
            ]);
        }
    }
    vars
}

/// The segment's words as `shlex.split` makes them, or a whitespace split where a quote is open.
fn words_of(segment: &str) -> Vec<String> {
    shlex_split(segment).unwrap_or_else(|| segment.split_whitespace().map(str::to_owned).collect())
}

/// Python's `shlex.split` (posix, whitespace-split, no comments): `None` on an open quote or a
/// trailing escape.
pub(crate) fn shlex_split(text: &str) -> Option<Vec<String>> {
    let mut out = Words::default();
    let mut chars = text.chars();
    while let Some(c) = chars.next() {
        if matches!(c, ' ' | '\t' | '\r' | '\n') {
            out.end();
            continue;
        }
        out.started = true;
        match c {
            '\\' => out.word.push(chars.next()?),
            '\'' => single_quoted(&mut chars, &mut out.word)?,
            '"' => double_quoted(&mut chars, &mut out.word)?,
            other => out.word.push(other),
        }
    }
    out.end();
    Some(out.words)
}

#[derive(Default)]
struct Words {
    words: Vec<String>,
    word: String,
    started: bool,
}

impl Words {
    fn end(&mut self) {
        if std::mem::take(&mut self.started) {
            self.words.push(std::mem::take(&mut self.word));
        }
    }
}

/// The inside of a single-quoted word: nothing escapes.
fn single_quoted(chars: &mut std::str::Chars, word: &mut String) -> Option<()> {
    loop {
        match chars.next()? {
            '\'' => return Some(()),
            other => word.push(other),
        }
    }
}

/// The inside of a double-quoted word: a backslash escapes only `"` and `\`.
fn double_quoted(chars: &mut std::str::Chars, word: &mut String) -> Option<()> {
    loop {
        match chars.next()? {
            '"' => return Some(()),
            '\\' => match chars.next()? {
                escaped @ ('"' | '\\') => word.push(escaped),
                other => {
                    word.push('\\');
                    word.push(other);
                }
            },
            other => word.push(other),
        }
    }
}

/// The command cut at its separators outside quotes, each kept: `[part, sep, part, …]`; with a
/// quote left open, cut at every separator.
fn segments_of(text: &str) -> Vec<String> {
    let chars: Vec<char> = text.chars().collect();
    let (mut parts, mut current, mut quote) = (Vec::new(), String::new(), None::<char>);
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        let escaped = c == '\\' && quote != Some('\'') && i + 1 < chars.len();
        let sep = (quote.is_none() && !escaped)
            .then(|| separator_at(&chars, i))
            .flatten();
        if let Some(sep) = sep {
            parts.push(std::mem::take(&mut current));
            parts.push(sep.to_owned());
            i += sep.len();
            continue;
        }
        let width = if escaped { 2 } else { 1 };
        current.extend(&chars[i..i + width]);
        if !escaped {
            quote = next_quote(quote, c);
        }
        i += width;
    }
    if quote.is_some() {
        return split_everywhere(&chars);
    }
    parts.push(current);
    parts
}

/// The quote open after `c`: its own closing ends it, a quote outside one opens it.
fn next_quote(quote: Option<char>, c: char) -> Option<char> {
    match quote {
        Some(q) if q == c => None,
        Some(q) => Some(q),
        None if c == '\'' || c == '"' => Some(c),
        None => None,
    }
}

fn separator_at(chars: &[char], i: usize) -> Option<&'static str> {
    SEPARATORS.into_iter().find(|sep| {
        sep.chars()
            .enumerate()
            .all(|(k, s)| chars.get(i + k) == Some(&s))
    })
}

/// `re.split` on the separators, captured: every separator cuts, quotes or not.
fn split_everywhere(chars: &[char]) -> Vec<String> {
    let (mut parts, mut current, mut i) = (Vec::new(), String::new(), 0);
    while i < chars.len() {
        if let Some(sep) = separator_at(chars, i) {
            parts.push(std::mem::take(&mut current));
            parts.push(sep.to_owned());
            i += sep.len();
        } else {
            current.push(chars[i]);
            i += 1;
        }
    }
    parts.push(current);
    parts
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_reader_of_the_project_is_named_and_a_filter_is_not() {
        let p = "/w/proj";
        assert_eq!(
            reads("grep -rn foo services/", p),
            Some(vec!["+services/".to_owned()])
        );
        assert_eq!(
            reads("cd svc\ngrep -rn foo .", p),
            Some(vec!["+.".to_owned()])
        );
        assert_eq!(reads("pytest | tail -5", p), None);
        assert_eq!(
            reads("docker logs x --tail 20 | grep -i 'expired session'", p),
            None
        );
        assert_eq!(reads("wc -c < \"$S/notes.md\"", p), None);
        assert_eq!(
            reads("for f in *.py; do cat $f; done", p),
            Some(vec!["+$f".to_owned()])
        );
        assert_eq!(reads("grep -rn foo", p), Some(vec!["*".to_owned()]));
        assert_eq!(
            reads("git show HEAD:a.py", p),
            Some(vec!["+show".to_owned(), "+HEAD:a.py".to_owned()])
        );
    }
}
