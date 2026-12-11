//! The key, asked of the Council before anything is downloaded into an agent or written: a key the
//! Council rejects would otherwise surface much later as a cryptic "not authenticated" on every
//! hook and MCP call, far from the command that caused it. The probe is the gateway the hooks use.
//! Only an install from a Council (download mode) has a Council to ask.

use std::path::Path;
use std::time::Duration;

use super::{Run, Source};
use crate::budget::Budget;
use crate::config::Config;
use crate::env::Env;
use crate::http::Http;

const PROBE_FOR: Duration = Duration::from_secs(15);

/// False when the Council rejected the key: the install stops, nothing written.
pub fn check(env: &Env, run: &Run) -> bool {
    let Source::Download { base, .. } = &run.source else {
        return true;
    };
    let Some(token) = env.get("AI_COUNCIL_API_TOKEN") else {
        eprintln!(
            "[warn] AI_COUNCIL_API_TOKEN not set — hooks and MCP will run unauthenticated and the"
        );
        eprintln!("       Council will 401 every call. Pass AI_COUNCIL_API_TOKEN=aic_... to authenticate.");
        return true;
    };
    judge(base, status(env, base, token))
}

/// The HTTP status of the probe, 0 when no answer came.
fn status(env: &Env, base: &str, token: &str) -> u16 {
    let mut config = Config::load(env, Path::new(""));
    config.timeout = PROBE_FOR;
    config.connect_timeout = PROBE_FOR;
    config.token = Some(token.to_owned());
    Http::new(&config)
        .patient()
        .get_within(
            &format!("{base}/api/v1/projects"),
            &Budget::unbounded(),
            PROBE_FOR,
        )
        .map_or(0, |answer| answer.status)
}

fn judge(base: &str, code: u16) -> bool {
    match code {
        200..=299 => println!("[ok] API token authenticated against {base} (HTTP {code})."),
        401 | 403 => {
            eprintln!("ERROR: {base} rejected AI_COUNCIL_API_TOKEN (HTTP {code}).");
            eprintln!(
                "       The token is missing, mistyped, expired, or revoked — installing now would"
            );
            eprintln!("       produce a setup that 401s on every hook and MCP call. Mint a fresh key under");
            eprintln!("       Profile -> API Keys and re-run with it:");
            eprintln!("         AI_COUNCIL_API_TOKEN=aic_... AI_COUNCIL_URL={base} \\");
            eprintln!("           sh -c \"$(curl -fsSL {base}/install-hooks.sh || echo exit 22)\"");
            return false;
        }
        0 => {
            eprintln!("[warn] could not reach {base}/api/v1/projects to validate the token");
            eprintln!(
                "       (network / DNS / a proxy in the way?). Continuing: the hooks archive did"
            );
            eprintln!(
                "       download from it, and the report to Council at the end retests the key."
            );
        }
        _ => {
            eprintln!("[warn] token validation returned HTTP {code} from {base} (expected 2xx).");
            eprintln!("       Continuing, but MCP / hooks may not authenticate — re-check AI_COUNCIL_URL and the token.");
        }
    }
    true
}
