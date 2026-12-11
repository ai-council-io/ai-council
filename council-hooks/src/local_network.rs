//! macOS's Local Network privacy, as the program meets it (defect 9b29b655, HK-7.33): on macOS 15
//! and later a program needs the person's permission to reach an address on the local network, and
//! without it the connection is refused as "No route to host (os error 65)". One place answers
//! "is this that refusal" and holds the words that send the person to the switch — the installer's
//! warning, the sentence for an MCP server left unattributed, and the bridge all read it.
//!
//! What it cannot know: whether the person has allowed it. Nothing readable without root says so,
//! and macOS keeps the permission per build (signing identifier and executable UUID —
//! `knowledge/note/4662037438b241eba8b55715b338cd66`), so every update may be asked again.

use std::net::{IpAddr, ToSocketAddrs};

/// macOS's code for a connection it refused a program without the Local Network permission
/// (EHOSTUNREACH, "No route to host") — measured on the owner's Mac.
pub const MACOS_NO_ROUTE: &str = "os error 65";

/// Where the person turns it on, in the words macOS's settings show.
pub const SWITCH: &str = "System Settings → Privacy & Security → Local Network → council-hooks";

/// Whether `said` — the words a failed connection to `url` came back with — is macOS refusing this
/// program the local network.
pub fn refused(said: &str, url: &str, os: &str) -> bool {
    os == "macos" && said.contains(MACOS_NO_ROUTE) && on_local_network(url)
}

/// What the person is told before macOS first asks: on macOS, with Council on the local network.
/// The window comes back after every update (HK-D20: Council keeps it rather than work around it),
/// so the sentence says that too.
pub fn warning(url: &str, os: &str) -> Option<String> {
    (os == "macos" && on_local_network(url)).then(|| {
        format!(
            "macOS will ask whether council-hooks may find devices on your local network, now and \
             again after each AI Council update: click Allow, or AI Council cannot reach {} from \
             your agents. If you clicked Don't Allow: {SWITCH}.",
            host_of(url)
        )
    })
}

/// Whether the address names a host on the local network: a private or link-local literal, a
/// `.local` name, or a name that resolves to such an address.
pub fn on_local_network(url: &str) -> bool {
    let host = host_of(url);
    if host.is_empty() {
        return false;
    }
    if host.ends_with(".local") {
        return true;
    }
    if let Ok(ip) = host.parse::<IpAddr>() {
        return private(ip);
    }
    (host.as_str(), 0)
        .to_socket_addrs()
        .is_ok_and(|mut found| found.any(|addr| private(addr.ip())))
}

fn host_of(url: &str) -> String {
    let rest = url.split_once("://").map_or(url, |(_, rest)| rest);
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    let authority = authority.rsplit_once('@').map_or(authority, |(_, at)| at);
    if let Some(bracketed) = authority.strip_prefix('[') {
        return bracketed.split(']').next().unwrap_or("").to_owned();
    }
    authority.split(':').next().unwrap_or("").to_lowercase()
}

fn private(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => v4.is_private() || v4.is_link_local(),
        IpAddr::V6(v6) => {
            let first = v6.segments()[0];
            first & 0xfe00 == 0xfc00 || first & 0xffc0 == 0xfe80
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{on_local_network, refused, warning, SWITCH};

    /// What the bridge said on the owner's Mac when macOS refused it (2026-11-26).
    const REFUSED_ON_THE_MAC: &str = "URLError: io: No route to host (os error 65)";

    #[test]
    fn private_link_local_and_dot_local_addresses_are_the_local_network() {
        for url in [
            "http://192.168.1.149/mcp",
            "http://10.0.0.5:8090/mcp",
            "https://172.20.1.1/",
            "http://169.254.3.3/mcp",
            "http://council.local/mcp",
            "http://[fd00::5]:8090/mcp",
            "http://[fe80::1]/mcp",
        ] {
            assert!(on_local_network(url), "{url}");
        }
        for url in [
            "http://8.8.8.8/mcp",
            "http://127.0.0.1:8090/mcp",
            "",
            "http://[::1]/",
        ] {
            assert!(!on_local_network(url), "{url}");
        }
    }

    #[test]
    fn only_macos_refusing_a_local_address_is_the_refusal() {
        assert!(refused(
            REFUSED_ON_THE_MAC,
            "http://192.168.1.149/mcp",
            "macos"
        ));
        for (said, url, os) in [
            (REFUSED_ON_THE_MAC, "http://192.168.1.149/mcp", "linux"),
            (REFUSED_ON_THE_MAC, "http://8.8.8.8/mcp", "macos"),
            (
                "Connection refused (os error 61)",
                "http://192.168.1.149/mcp",
                "macos",
            ),
        ] {
            assert!(!refused(said, url, os), "{os} {url} {said}");
        }
    }

    #[test]
    fn the_warning_is_for_a_mac_with_council_on_the_local_network() {
        let said = warning("http://192.168.1.149/mcp", "macos").unwrap();
        assert!(
            said.contains("click Allow") && said.contains(SWITCH),
            "{said}"
        );
        assert!(said.contains("192.168.1.149"), "{said}");
        assert!(said.contains("after each AI Council update"), "{said}");
        assert_eq!(warning("http://192.168.1.149/mcp", "linux"), None);
        assert_eq!(warning("https://council.example.com/mcp", "macos"), None);
    }
}
