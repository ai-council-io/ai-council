//! The hook program's path as the first word of a hook command, written so that every shell the
//! agent may hand the command to reads it back as that path. On Linux and macOS that shell is a
//! POSIX one; on Windows each agent picks its own — the registry names them per agent
//! (`install.hooks.windows_shells`) — and no one form is read by all of them: cmd takes a bare
//! word with either separator, and `"…"` only when the agent hands it the command as written — a
//! runtime that quotes the command as an argument for it (`cmd-argv`) turns those quotes into
//! `\"`; PowerShell takes a bare word and `& '…'` (a command line starting with a quoted string is
//! an expression to it); Git Bash eats the backslashes of a bare Windows path; an agent that runs
//! no shell (`no-shell`) splits the line itself and takes a bare path or `"…"`.
//!
//! What it does not do: know a shell the registry does not name. An agent whose Windows shells are
//! not recorded gets no form at all, and its caller refuses the level in words rather than writing a
//! command nobody has seen run.

use std::path::Path;

/// A shell an agent hands its hook command to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Shell {
    /// `sh -c` / `$SHELL -lc` on Linux and macOS.
    Posix,
    /// `cmd.exe /C` given the command line as written (Codex: `raw_arg`).
    Cmd,
    /// `cmd.exe /C` given the command line as one argument a runtime quoted for it (Node's
    /// `spawn`, Rust's `Command::arg`): its own `"` arrive escaped as `\"`, which cmd does not read.
    CmdArgv,
    /// Windows PowerShell 5.1 or PowerShell 7.
    Powershell,
    /// Git for Windows' bash, which some agents use when they find it.
    GitBash,
    /// No shell: the agent splits the line into words itself — quotes group a word and one layer of
    /// them is taken off, backslashes stay — and starts the program directly (Hermes Agent on
    /// Windows: `split_command_line`, then `Popen(argv, shell=False)`).
    Direct,
    /// The POSIX interpreter `mvdan.cc/sh` built into the agent, which parses the line itself on every
    /// OS and starts the program from it — a backslash in a bare word is an escape there (Crush).
    MvdanSh,
}

impl Shell {
    /// The registry's name of a Windows shell (`install.hooks.windows_shells`).
    pub fn of_name(name: &str) -> Option<Self> {
        match name {
            "cmd" => Some(Self::Cmd),
            "cmd-argv" => Some(Self::CmdArgv),
            "powershell" => Some(Self::Powershell),
            "git-bash" => Some(Self::GitBash),
            "no-shell" => Some(Self::Direct),
            "mvdan-sh" => Some(Self::MvdanSh),
            _ => None,
        }
    }

    /// Whether `a || b` means "b when a failed" here: not in Windows PowerShell 5.1, and not where
    /// no shell reads the line at all.
    fn has_or_operator(self) -> bool {
        !matches!(self, Self::Powershell | Self::Direct)
    }
}

/// `install.hooks.windows_shells` of an agent's record; a name the registry check refuses is skipped.
pub fn windows_shells(entry: &serde_json::Value) -> Vec<Shell> {
    entry["windows_shells"]
        .as_array()
        .map(|names| {
            names
                .iter()
                .filter_map(|name| name.as_str().and_then(Shell::of_name))
                .collect()
        })
        .unwrap_or_default()
}

/// Why no hook of `agent` was registered in `file`: its Windows shells are not recorded, or the
/// program's path is one they cannot all read in any one form.
pub fn no_word(agent: &str, program: &str, shells: &[Shell], file: &Path) -> String {
    let file = file.display();
    if shells.is_empty() {
        return format!(
            "how {agent} runs a hook command on Windows is not recorded in Council's registry of \
             agents, so no hook was registered in {file}"
        );
    }
    format!(
        "the hook program's path {program} cannot be written in one form that {shells:?} all read, \
         so no hook was registered in {file}"
    )
}

/// The shells this machine's agent may use: POSIX off Windows, the registry's list on it.
pub fn shells_here(windows_shells: &[Shell]) -> Vec<Shell> {
    if cfg!(windows) {
        windows_shells.to_vec()
    } else {
        vec![Shell::Posix]
    }
}

/// `path` as a word every one of `shells` reads back as `path`, or `None` when there is no such
/// form (or no shell is named).
pub fn program_word(path: &str, shells: &[Shell]) -> Option<String> {
    if shells.is_empty() {
        return None;
    }
    if shells.iter().all(|shell| *shell == Shell::Posix) {
        return Some(posix_quoted(path));
    }
    FORMS
        .iter()
        .filter(|form| shells.iter().all(|shell| form.read_by.contains(shell)))
        .find_map(|form| (form.write)(path))
}

/// Whether a command for `shells` may carry a guard written as `|| …`.
pub fn takes_guard(shells: &[Shell]) -> bool {
    shells.iter().all(|shell| shell.has_or_operator())
}

struct Form {
    read_by: &'static [Shell],
    write: fn(&str) -> Option<String>,
}

/// In the order they are tried: the plainer form first. Who reads what was measured on Windows
/// Server 2022 (`knowledge/note/b84715a83f1749d9b3985a24833e159a`; `MvdanSh` in Crush 0.104.0,
/// HK-7.19); `Direct` is read off Hermes's splitter (HK-7.15), and `C:/…` is not claimed for it
/// because nobody ran that form there.
const FORMS: [Form; 4] = [
    Form {
        read_by: &[Shell::Cmd, Shell::CmdArgv, Shell::Powershell, Shell::Direct],
        write: bare_backslashed,
    },
    Form {
        read_by: &[
            Shell::Cmd,
            Shell::CmdArgv,
            Shell::Powershell,
            Shell::GitBash,
            Shell::MvdanSh,
        ],
        write: bare_slashed,
    },
    Form {
        read_by: &[Shell::Cmd, Shell::GitBash, Shell::Direct, Shell::MvdanSh],
        write: double_quoted,
    },
    Form {
        read_by: &[Shell::Powershell],
        write: powershell_called,
    },
];

/// Characters no shell above reads specially in the middle of a word.
fn plain(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || b"._-:~".contains(&byte)
}

fn bare_backslashed(path: &str) -> Option<String> {
    let word = path.replace('/', "\\");
    word.bytes().all(|b| plain(b) || b == b'\\').then_some(word)
}

fn bare_slashed(path: &str) -> Option<String> {
    let word = path.replace('\\', "/");
    word.bytes().all(|b| plain(b) || b == b'/').then_some(word)
}

/// `"…"`: cmd keeps what is inside, bash keeps a backslash before an ordinary character. Refused
/// for what either would still read: `%` (cmd's variables), `$`, `` ` ``, `!`, `"` and `\\`.
fn double_quoted(path: &str) -> Option<String> {
    let word = path.replace('/', "\\");
    let read = |b: u8| b"\"%$`!".contains(&b);
    (!word.bytes().any(read) && !word.contains("\\\\")).then(|| format!("\"{word}\""))
}

/// `& '…'`: the call operator, and a literal string in which only `'` is doubled.
fn powershell_called(path: &str) -> Option<String> {
    let word = path.replace('/', "\\");
    Some(format!("& '{}'", word.replace('\'', "''")))
}

/// The first word of a hook command, read back from any form `program_word` writes: `& '…'`,
/// `"…"`, POSIX quoting, or a bare word (whose backslashes are a Windows path's, not escapes).
pub fn first_word(command: &str) -> Option<String> {
    let command = command.trim_start();
    if let Some(rest) = command.strip_prefix("& '") {
        return Some(powershell_literal(rest));
    }
    if let Some(rest) = command.strip_prefix('"') {
        return rest.split_once('"').map(|(word, _)| word.to_owned());
    }
    if command.starts_with('\'') {
        return crate::bash_reads::shlex_split(command)?.into_iter().next();
    }
    command.split_whitespace().next().map(str::to_owned)
}

/// The text of a PowerShell literal string up to its closing `'`, with `''` read as `'`.
fn powershell_literal(rest: &str) -> String {
    let mut out = String::new();
    let mut chars = rest.chars().peekable();
    while let Some(c) = chars.next() {
        if c != '\'' {
            out.push(c);
        } else if chars.peek() == Some(&'\'') {
            out.push('\'');
            chars.next();
        } else {
            break;
        }
    }
    out
}

/// Whether `word` names the program at `marker` (a path without its `.exe`), whichever separators
/// either was written with — a Windows command may carry the path with `/`.
pub fn names_program(word: &str, marker: &str) -> bool {
    word.replace('\\', "/")
        .starts_with(&marker.replace('\\', "/"))
}

/// `word` as a POSIX shell reads it back: bare when it holds only characters no shell treats
/// specially, single-quoted otherwise (Python's `shlex.quote`).
pub fn posix_quoted(word: &str) -> String {
    let safe = |b: u8| b.is_ascii_alphanumeric() || b"@%+=:,./_-".contains(&b);
    if !word.is_empty() && word.bytes().all(safe) {
        return word.to_owned();
    }
    format!("'{}'", word.replace('\'', "'\"'\"'"))
}

#[cfg(test)]
mod tests {
    use super::Shell::{Cmd, CmdArgv, Direct, GitBash, MvdanSh, Posix, Powershell};
    use super::*;

    const PLAIN: &str = r"C:\Users\anna\.claude\hooks\ai-council-bin\council-hooks.exe";
    const SPACED: &str = r"C:\Users\Anna Lee\.claude\hooks\ai-council-bin\council-hooks.exe";

    #[test]
    fn off_windows_the_word_is_posix_quoted() {
        assert_eq!(
            program_word("/home/a b/x", &[Posix]).as_deref(),
            Some("'/home/a b/x'")
        );
        assert_eq!(
            program_word("/home/a/x", &[Posix]).as_deref(),
            Some("/home/a/x")
        );
    }

    #[test]
    fn a_plain_path_is_bare_for_cmd_and_powershell() {
        for shells in [&[Cmd][..], &[Powershell], &[Cmd, Powershell]] {
            assert_eq!(
                program_word(PLAIN, shells).as_deref(),
                Some(PLAIN),
                "{shells:?}"
            );
        }
    }

    #[test]
    fn git_bash_gets_forward_slashes_or_double_quotes() {
        assert_eq!(
            program_word(PLAIN, &[Powershell, GitBash]).as_deref(),
            Some("C:/Users/anna/.claude/hooks/ai-council-bin/council-hooks.exe")
        );
        assert_eq!(
            program_word(PLAIN, &[Cmd, GitBash]).as_deref(),
            Some("C:/Users/anna/.claude/hooks/ai-council-bin/council-hooks.exe")
        );
        assert_eq!(
            program_word(SPACED, &[Cmd, GitBash]),
            Some(format!("\"{SPACED}\""))
        );
    }

    #[test]
    fn a_path_with_a_space_is_quoted_for_the_shell_that_reads_it() {
        assert_eq!(program_word(SPACED, &[Cmd]), Some(format!("\"{SPACED}\"")));
        assert_eq!(
            program_word(SPACED, &[Powershell]),
            Some(format!("& '{SPACED}'"))
        );
        assert_eq!(program_word(SPACED, &[Cmd, Powershell]), None);
        assert_eq!(program_word(SPACED, &[Powershell, GitBash]), None);
    }

    #[test]
    fn what_a_shell_would_still_read_is_never_double_quoted() {
        assert_eq!(program_word(r"C:\Users\a%b%\x.exe", &[Cmd]), None);
        assert_eq!(program_word(r"C:\Users\a$b\x.exe", &[Cmd, GitBash]), None);
        assert_eq!(
            program_word(r"C:\Users\o'neil x\x.exe", &[Powershell]).as_deref(),
            Some(r"& 'C:\Users\o''neil x\x.exe'")
        );
    }

    #[test]
    fn every_written_form_reads_back_as_the_program() {
        let marker = r"C:\Users\Anna Lee\.claude\hooks\ai-council-bin\council-hooks";
        let plain_marker = r"C:\Users\anna\.claude\hooks\ai-council-bin\council-hooks";
        let cases = [
            (SPACED, &[Cmd][..], marker),
            (SPACED, &[Powershell], marker),
            (PLAIN, &[Powershell, GitBash], plain_marker),
            (PLAIN, &[Cmd], plain_marker),
            (
                "/home/a b/.claude/hooks/ai-council-bin/council-hooks",
                &[Posix],
                "/home/a b/",
            ),
        ];
        for (path, shells, marker) in cases {
            let word = program_word(path, shells).unwrap();
            let command = format!("{word} --agent codex update-notice");
            let read = first_word(&command).unwrap();
            assert!(names_program(&read, marker), "{command:?} read as {read:?}");
        }
        assert_eq!(
            first_word(r"& 'C:\o''neil\x.exe' --agent a b").as_deref(),
            Some(r"C:\o'neil\x.exe")
        );
        assert!(!names_program(r"C:\other\council-hooks.exe", plain_marker));
    }

    /// Measured on Windows Server 2022 (HK-7.14): Node's `spawn` hands cmd the command as one quoted
    /// argument, its own `"` escaped as `\"`, and cmd then names `\"C:\…\"` as the program.
    #[test]
    fn a_cmd_handed_an_argument_never_gets_double_quotes() {
        assert_eq!(program_word(SPACED, &[CmdArgv]), None);
        assert_eq!(program_word(SPACED, &[CmdArgv, GitBash]), None);
        assert_eq!(
            program_word(PLAIN, &[CmdArgv]).as_deref(),
            Some(PLAIN),
            "a bare path survives the runtime's quoting"
        );
    }

    #[test]
    fn qwen_s_shells_get_forward_slashes() {
        assert_eq!(
            program_word(PLAIN, &[CmdArgv, Powershell, GitBash]).as_deref(),
            Some("C:/Users/anna/.claude/hooks/ai-council-bin/council-hooks.exe")
        );
    }

    /// The registry's own records: Qwen Code hands cmd an escaped argument (Node `spawn`), Codex
    /// hands it the command as written (`raw_arg`) — each gets a form its launch was seen to run.
    #[test]
    fn each_cmd_agent_of_the_registry_gets_a_form_its_launch_runs() {
        let table: serde_json::Value = serde_json::from_str(crate::agents::TABLE).unwrap();
        let shells_of = |id: &str| {
            let agent = table["agents"]
                .as_array()
                .unwrap()
                .iter()
                .find(|a| a["id"] == id)
                .unwrap()
                .clone();
            windows_shells(&agent["install"]["hooks"])
        };
        assert_eq!(
            program_word(PLAIN, &shells_of("qwen-code")).as_deref(),
            Some("C:/Users/anna/.claude/hooks/ai-council-bin/council-hooks.exe")
        );
        assert_eq!(program_word(SPACED, &shells_of("qwen-code")), None);
        assert_eq!(
            program_word(PLAIN, &shells_of("codex")).as_deref(),
            Some(PLAIN)
        );
        assert_eq!(
            program_word(SPACED, &shells_of("codex")),
            Some(format!("\"{SPACED}\""))
        );
    }

    /// Hermes Agent 0.23.3 on Windows splits the line itself (`shlex` without POSIX rules, one layer
    /// of quotes taken off a word) and starts the program with no shell: a bare path and `"…"` are
    /// read, PowerShell's `& '…'` is two words that name nothing, and `||` is no operator.
    #[test]
    fn an_agent_that_splits_the_line_itself_gets_a_bare_path_or_double_quotes() {
        assert_eq!(program_word(PLAIN, &[Direct]).as_deref(), Some(PLAIN));
        assert_eq!(
            program_word(SPACED, &[Direct]),
            Some(format!("\"{SPACED}\""))
        );
        assert_eq!(
            program_word(r"C:\Users\o'neil x\x.exe", &[Direct]).as_deref(),
            Some(r#""C:\Users\o'neil x\x.exe""#)
        );
        assert!(!takes_guard(&[Direct]));
    }

    /// The registry's records of the two agents measured in HK-7.15: Antigravity 1.5.20 runs
    /// `cmd /s /c "<command>"` with the line as written; Hermes Agent runs no shell.
    #[test]
    fn antigravity_and_hermes_get_a_form_their_launch_runs() {
        let table: serde_json::Value = serde_json::from_str(crate::agents::TABLE).unwrap();
        for id in ["antigravity", "hermes"] {
            let agent = table["agents"]
                .as_array()
                .unwrap()
                .iter()
                .find(|a| a["id"] == id)
                .unwrap()
                .clone();
            let shells = windows_shells(&agent["install"]["hooks"]);
            assert_eq!(program_word(PLAIN, &shells).as_deref(), Some(PLAIN), "{id}");
            assert_eq!(
                program_word(SPACED, &shells),
                Some(format!("\"{SPACED}\"")),
                "{id}"
            );
        }
    }

    /// Crush 0.104.0 on Windows Server 2022 (HK-7.19): its embedded interpreter ran `C:/…`, `"C:\…"`
    /// and `'C:\…'` (with a space too), and answered "not found" to a bare `C:\…` — a backslash in a
    /// bare word is an escape there — and nothing at all to `& '…'`.
    #[test]
    fn crush_s_interpreter_never_gets_a_bare_backslashed_path() {
        assert_eq!(
            program_word(PLAIN, &[MvdanSh]).as_deref(),
            Some("C:/Users/anna/.claude/hooks/ai-council-bin/council-hooks.exe")
        );
        assert_eq!(
            program_word(SPACED, &[MvdanSh]),
            Some(format!("\"{SPACED}\""))
        );
        assert!(takes_guard(&[MvdanSh]));
    }

    /// The registry's record of Crush: a form its interpreter was seen to run, for a plain path and
    /// for one with a space.
    #[test]
    fn crush_gets_a_form_its_interpreter_runs() {
        let table: serde_json::Value = serde_json::from_str(crate::agents::TABLE).unwrap();
        let crush = table["agents"]
            .as_array()
            .unwrap()
            .iter()
            .find(|a| a["id"] == "crush")
            .unwrap()
            .clone();
        let shells = windows_shells(&crush["install"]["hooks"]);
        assert_eq!(
            program_word(PLAIN, &shells).as_deref(),
            Some("C:/Users/anna/.claude/hooks/ai-council-bin/council-hooks.exe")
        );
        assert_eq!(program_word(SPACED, &shells), Some(format!("\"{SPACED}\"")));
    }

    #[test]
    fn cmd_reads_forward_slashes() {
        assert_eq!(
            program_word(PLAIN, &[Cmd, Powershell, GitBash]).as_deref(),
            Some("C:/Users/anna/.claude/hooks/ai-council-bin/council-hooks.exe")
        );
    }

    #[test]
    fn no_named_shell_gives_no_word() {
        assert_eq!(program_word(PLAIN, &[]), None);
    }

    #[test]
    fn a_guard_is_kept_off_powershell() {
        assert!(takes_guard(&[Posix]));
        assert!(takes_guard(&[Cmd, GitBash]));
        assert!(!takes_guard(&[Powershell]));
    }

    #[test]
    fn the_registry_names_three_windows_shells() {
        assert_eq!(Shell::of_name("cmd"), Some(Cmd));
        assert_eq!(Shell::of_name("powershell"), Some(Powershell));
        assert_eq!(Shell::of_name("git-bash"), Some(GitBash));
        assert_eq!(Shell::of_name("no-shell"), Some(Direct));
        assert_eq!(Shell::of_name("mvdan-sh"), Some(MvdanSh));
        assert_eq!(Shell::of_name("sh"), None);
    }
}
