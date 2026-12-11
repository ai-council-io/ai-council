//! A line of the install that asks the person to do something, made to catch the eye: bold yellow
//! when the install talks to a terminal, the same words without colour anywhere else — the update's
//! log, a redirected output, a test — and when the person asked for no colour (`NO_COLOR`, any
//! non-empty value) or the terminal cannot show it (`TERM=dumb`). The words alone say everything;
//! colour only makes them easier to find.

use std::io::IsTerminal;

use crate::env::Env;

const BOLD_YELLOW: &str = "\x1b[1;33m";
const RESET: &str = "\x1b[0m";

/// `text` as the install prints it to its standard output.
pub fn line(env: &Env, text: &str) -> String {
    let terminal = std::io::stdout().is_terminal();
    if wanted(terminal, env.get("NO_COLOR"), env.get("TERM")) {
        format!("{BOLD_YELLOW}{text}{RESET}")
    } else {
        text.to_owned()
    }
}

fn wanted(terminal: bool, no_color: Option<&str>, term: Option<&str>) -> bool {
    terminal && no_color.is_none_or(str::is_empty) && term != Some("dumb")
}

#[cfg(test)]
mod tests {
    use super::wanted;

    #[test]
    fn colour_only_on_a_terminal_that_can_show_it_and_was_not_asked_for_none() {
        assert!(wanted(true, None, Some("xterm-256color")));
        assert!(wanted(true, Some(""), None));
        assert!(!wanted(false, None, Some("xterm-256color")));
        assert!(!wanted(true, Some("1"), Some("xterm-256color")));
        assert!(!wanted(true, None, Some("dumb")));
    }
}
