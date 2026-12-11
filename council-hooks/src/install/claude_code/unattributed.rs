//! The person's sentence for an MCP server registered in its direct HTTP form because the session
//! bridge failed its probe (HK-7.22): what does not work, what happened, and what to do. The
//! installer records it as the level's `partly` outcome, and from there it reaches the session
//! (`install-status`) and Council's record of the computer (`report-machine`).
//!
//! The probe's own vocabulary stays out of it (HK-7.47): a person reading "URLError: io: Connection
//! refused (os error 111)" learns neither what is broken nor what to do, and "Fix that" sends them
//! after something they did not choose. A cause Council recognises is said in words; one it does
//! not is shown as the check's own words, said to be so.
//!
//! Not judged here: whether the cause is lasting. A probe that failed once is said, and the next
//! install that gets through replaces the sentence.

use crate::local_network;

/// How much of the check's own words the sentence carries when it has to show them.
const CAUSE_CHARS: usize = 300;

pub fn sentence(said: &str, url: &str, os: &str) -> String {
    format!(
        "its calls are not tied to the session, so the session's activity record is missing them. \
         {}. {}",
        cause(said, url),
        advice(said, url, os)
    )
}

/// What went wrong, as the person can picture it. Nothing answering at the address Council was
/// given covers the common failures that all mean one thing; anything else is the check's own
/// words, and the sentence says so instead of dressing them up.
fn cause(said: &str, url: &str) -> String {
    let words = bridge_error(said).unwrap_or_else(|| said.to_owned());
    if unreachable(&words) {
        return format!("Nothing answered at {url} when Council checked its session bridge");
    }
    format!(
        "Council's session bridge did not pass its check, which said: {}",
        one_line(&words)
    )
}

/// Whether nothing came back at all — the one cause worth translating, because its remedy is the
/// person's: the address, the network, or Council itself.
fn unreachable(words: &str) -> bool {
    ["could not reach", "Connection refused", "No route to host"]
        .iter()
        .any(|mark| words.contains(mark))
}

fn advice(said: &str, url: &str, os: &str) -> String {
    if local_network::refused(said, url, os) {
        return format!(
            "macOS did not let council-hooks reach Council on your local network: turn it on in \
             {}, then run the install command from Profile → API Keys again",
            local_network::SWITCH
        );
    }
    "If this computer can reach Council, running the install command from Profile → API Keys \
     again usually settles it"
        .to_owned()
}

/// The probe's words as one line, clipped, without a closing full stop of their own. A JSON-RPC
/// error from the bridge gives its message's first sentence: the rest is the bridge's own advice,
/// which this sentence replaces.
fn one_line(said: &str) -> String {
    let said = bridge_error(said).unwrap_or_else(|| said.to_owned());
    let words: Vec<&str> = said.split_whitespace().collect();
    let line: String = words.join(" ").chars().take(CAUSE_CHARS).collect();
    line.trim_end_matches('.').to_owned()
}

fn bridge_error(said: &str) -> Option<String> {
    let message = said.lines().find_map(|line| {
        let answer: serde_json::Value = serde_json::from_str(line.trim()).ok()?;
        answer["error"]["message"].as_str().map(str::to_owned)
    })?;
    let first = message.split(". ").next().unwrap_or(&message);
    Some(first.to_owned())
}

#[cfg(test)]
mod tests {
    use super::sentence;

    /// What the bridge said on the owner's Mac when macOS refused it (defect 9b29b655).
    const REFUSED_ON_THE_MAC: &str = "ai-council bridge: upstream request failed \
        (http://192.168.1.149/mcp): URLError: io: No route to host (os error 65)\n";
    const LOCAL_NETWORK: &str = "Privacy & Security → Local Network → council-hooks";

    #[test]
    fn a_mac_refused_the_local_network_is_told_where_to_allow_it() {
        let said = sentence(REFUSED_ON_THE_MAC, "http://192.168.1.149/mcp", "macos");
        assert!(said.contains(LOCAL_NETWORK), "{said}");
        assert!(
            said.contains("Nothing answered at http://192.168.1.149/mcp"),
            "{said}"
        );
        assert!(!said.contains("os error"), "{said}");
        assert!(!said.contains('\n'), "{said}");
    }

    #[test]
    fn a_local_name_and_a_private_v6_address_are_the_local_network() {
        for url in ["http://council.local/mcp", "http://[fd00::5]:8090/mcp"] {
            let said = sentence(REFUSED_ON_THE_MAC, url, "macos");
            assert!(said.contains(LOCAL_NETWORK), "{url}: {said}");
        }
    }

    #[test]
    fn the_same_words_elsewhere_do_not_send_the_person_to_macos_settings() {
        let cases = [
            (REFUSED_ON_THE_MAC, "http://192.168.1.149/mcp", "linux"),
            (REFUSED_ON_THE_MAC, "http://8.8.8.8/mcp", "macos"),
            (
                "Connection refused (os error 61)",
                "http://192.168.1.149/mcp",
                "macos",
            ),
        ];
        for (said, url, os) in cases {
            let line = sentence(said, url, os);
            assert!(!line.contains(LOCAL_NETWORK), "{os} {url}: {line}");
            assert!(line.contains("Profile → API Keys"), "{line}");
        }
    }

    /// What the probe said on this machine, 2026-12-01, against an address nobody listens on.
    const REFUSED_HERE: &str = r#"{"jsonrpc":"2.0","id":0,"error":{"code":-32001,"message":"ai-council bridge could not reach http://127.0.0.1:9/mcp: URLError: io: Connection refused (os error 111). to go back to the direct HTTP registration (which works, but records every call unattributed), re-run the installer with AI_COUNCIL_MCP_TRANSPORT=http."}}"#;

    /// What the bridge said when it was asked about something it could not do (a JSON-RPC error):
    /// the sentence keeps the message's first sentence and none of the bridge's own advice, which
    /// this sentence replaces.
    const BRIDGE_ANSWERED: &str = r#"{"jsonrpc":"2.0","id":0,"error":{"code":-32001,"message":"the bridge got no answer from Council's MCP server (HTTP 502). to go back to the direct HTTP registration, re-run the installer with AI_COUNCIL_MCP_TRANSPORT=http."}}"#;

    #[test]
    fn a_bridge_error_is_said_as_its_cause_without_the_protocol_or_its_advice() {
        let said = sentence(BRIDGE_ANSWERED, "http://council.local/mcp", "linux");
        assert!(
            said.contains(
                "which said: the bridge got no answer from Council's MCP server (HTTP 502)"
            ),
            "{said}"
        );
        for noise in ["jsonrpc", "-32001", "AI_COUNCIL_MCP_TRANSPORT"] {
            assert!(!said.contains(noise), "{noise}: {said}");
        }
    }

    #[test]
    fn the_probe_s_words_are_clipped_to_one_short_line() {
        let long = "x ".repeat(1000);
        let said = sentence(&long, "http://127.0.0.1:9/mcp", "linux");
        assert!(said.len() < 700, "{}", said.len());
    }

    /// The person's line, not the instrument's (HK-7.47): what does not work, what happened, what to
    /// do. The address stays — it is the one thing the person can point at — and the probe's own
    /// vocabulary does not reach them.
    #[test]
    fn the_person_is_told_what_broke_and_what_to_do_without_the_probe_s_words() {
        let said = sentence(REFUSED_HERE, "http://127.0.0.1:9/mcp", "linux");
        assert!(said.contains("http://127.0.0.1:9"), "{said}");
        for noise in [
            "URLError",
            "os error",
            "jsonrpc",
            "-32001",
            "AI_COUNCIL_MCP_TRANSPORT",
        ] {
            assert!(!said.contains(noise), "{noise}: {said}");
        }
        assert!(said.contains("not tied to the session"), "{said}");
        assert!(said.contains("Profile → API Keys"), "{said}");
    }

    /// A cause nobody has taught Council to translate is shown as the check's own words, marked as
    /// such — better than a sentence that hides what the check said.
    #[test]
    fn a_cause_that_is_not_a_known_one_is_shown_as_the_check_s_own_words() {
        let said = sentence(
            "the bridge answered HTTP 500",
            "http://council.local/mcp",
            "linux",
        );
        assert!(said.contains("the bridge answered HTTP 500"), "{said}");
        assert!(said.contains("Profile → API Keys"), "{said}");
    }
}
