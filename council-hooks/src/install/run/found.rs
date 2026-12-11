//! The agents on this machine, as the registry the program carries finds them (`agents_here`), and
//! the refusal of a machine where none of them is one Council installs into (HK-D10), said before
//! anything of Council is on disk.

use crate::agents;
use crate::agents_here::{self, Found};
use crate::env::Env;

/// The agents found here; `None` when the registry the program carries cannot be read, which is
/// said, and then the agents are not known.
pub fn agents(env: &Env) -> Option<Vec<Found>> {
    match agents::checked() {
        Ok(table) => Some(agents_here::found(&table, env, std::env::consts::OS)),
        Err(problems) => {
            eprintln!(
                "[warn] the agents on this machine could not be listed: {}",
                problems.join("; ")
            );
            None
        }
    }
}

/// True — and said — when no agent found has a target: nothing is installed.
pub fn refused(found: &[Found]) -> bool {
    if found.iter().any(|agent| !agent.levels.is_empty()) {
        return false;
    }
    eprintln!("ERROR: no agent Council can install into was found on this machine, so nothing was installed.");
    if !found.is_empty() {
        eprintln!("       Found, but Council does not install into them yet:");
        for agent in found {
            eprintln!("         - {} ({})", agent.name, agent.seen);
        }
    }
    eprintln!(
        "       The agents Council looks for are listed by 'council-hooks agents'. Install one it"
    );
    eprintln!("       installs into (Claude Code: https://code.claude.com) and run this again.");
    true
}
