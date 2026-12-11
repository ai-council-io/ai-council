//! Paths as the hooks compare and send them: `/` between segments on every OS.
//!
//! Claude Code on Windows hands a hook `C:\proj\scripts\x.py` and `CLAUDE_PROJECT_DIR` with `\`
//! (measured HK-0.3, HK-4.1). The program compares paths as text — `{root}/…` prefixes,
//! territories split on `/` — and Council knows a project's files by the repository path git
//! prints, with `/`. Windows takes `/` as a separator too, so a path made forward here is still
//! one the system opens. Nothing changes on other systems, where `\` is a character of a name.
//!
//! What it does not do: the paths inside a shell command (`cd`, redirections, operands). An agent's
//! shell tool on Windows is Git Bash, whose paths are POSIX already (`knowledge/note/21ec734f7b5844918dde8ada5099ff0a`).

/// The path with `/` between its segments on Windows; as it is elsewhere.
pub fn forward(text: &str) -> String {
    forward_on(text, cfg!(windows))
}

/// `forward` as it reads on Windows (`windows`) or elsewhere — the rule, testable on any system.
pub fn forward_on(text: &str, windows: bool) -> String {
    if windows {
        text.replace('\\', "/")
    } else {
        text.to_owned()
    }
}

/// Whether a path is absolute: `/…` everywhere, and `X:/…` or `X:\…` on Windows.
pub fn is_absolute(text: &str) -> bool {
    is_absolute_on(text, cfg!(windows))
}

/// `is_absolute` as it reads on Windows (`windows`) or elsewhere.
pub fn is_absolute_on(text: &str, windows: bool) -> bool {
    if text.starts_with('/') {
        return true;
    }
    let bytes = text.as_bytes();
    windows
        && bytes.len() >= 3
        && bytes[0].is_ascii_alphabetic()
        && bytes[1] == b':'
        && matches!(bytes[2], b'/' | b'\\')
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn windows_paths_are_made_forward_and_others_are_left_alone() {
        assert_eq!(
            forward_on(r"C:\hk41\probe\scripts\x.py", true),
            "C:/hk41/probe/scripts/x.py"
        );
        assert_eq!(forward_on(r"scripts\x.py", true), "scripts/x.py");
        assert_eq!(forward_on(r"odd\name", false), r"odd\name");
        assert_eq!(forward_on("/w/a.rs", true), "/w/a.rs");
    }

    #[test]
    fn a_drive_path_is_absolute_on_windows_only() {
        assert!(is_absolute_on(r"C:\hk41\x.py", true));
        assert!(is_absolute_on("d:/x.py", true));
        assert!(!is_absolute_on("C:/x.py", false));
        assert!(!is_absolute_on("C:", true));
        assert!(!is_absolute_on(r"scripts\x.py", true));
        assert!(is_absolute_on("/w/a.rs", false));
        assert!(!is_absolute_on("a.rs", false));
    }
}
