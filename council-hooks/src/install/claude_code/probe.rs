//! Whether the session bridge can serve this machine: one `initialize` sent through the program's
//! own `mcp-bridge`, exactly as Claude Code will start it, to the endpoint it will be registered
//! with. A real round trip, not a check that the file is there: the question is whether the program
//! runs here AND reaches Council with this key.
//!
//! The bridge answers `initialize` itself while Council cannot (HK-7.44); that answer is marked, and
//! the probe counts it as the failure it reports.
//!
//! What it does not see: a bridge that breaks after the install. That is why the HTTP form stays one
//! command away (`AI_COUNCIL_MCP_TRANSPORT=http`), and the bridge repeats it in its own error.

use std::path::Path;
use std::process::Command;
use std::time::Duration;

use crate::child::{self, NoAnswer};

const INITIALIZE: &str = r#"{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"install-hooks","version":"0"}}}"#;

/// What the bridge may take for its one request; the wait on it is longer, so the bridge's own
/// timeout is what ends a probe of an unreachable server.
const BRIDGE_TIMEOUT_S: &str = "10";
const WAIT: Duration = Duration::from_secs(30);

/// How much of what the bridge said goes into the warning.
const SHOWN: usize = 2000;

/// `Ok` when the bridge answered with a result; otherwise what it said, for the person.
pub fn bridge_answers(program: &Path, url: &str, auth: &str) -> Result<(), String> {
    let mut command = Command::new(program);
    command
        .arg("mcp-bridge")
        .env("AI_COUNCIL_MCP_URL", url)
        .env("AI_COUNCIL_MCP_TOKEN", auth)
        .env("AI_COUNCIL_MCP_BRIDGE_TIMEOUT_S", BRIDGE_TIMEOUT_S)
        .env("AI_COUNCIL_SESSION_MARKER_DIR", "");
    let line = format!("{INITIALIZE}\n");
    let done = match child::capture_fed_within(&mut command, line.as_bytes(), WAIT) {
        Ok(done) => done,
        Err(NoAnswer::NotStarted(why)) => {
            return Err(format!(
                "the bridge could not be started ({}): {why}",
                program.display()
            ))
        }
        Err(NoAnswer::Unfinished) => {
            return Err(format!(
                "the bridge did not end within {} s",
                WAIT.as_secs()
            ))
        }
    };
    verdict(&done.stdout, &done.stderr)
}

fn verdict(stdout: &[u8], stderr: &[u8]) -> Result<(), String> {
    let answered = String::from_utf8_lossy(stdout).into_owned();
    let stderr = String::from_utf8_lossy(stderr);
    let said = match answered_by(&answered) {
        Answered::Council => return Ok(()),
        // The bridge answered for a Council it could not reach; its stderr says why.
        Answered::StandIn => stderr.into_owned(),
        Answered::Nobody => answered + &stderr,
    };
    Err(said.chars().take(SHOWN).collect())
}

enum Answered {
    Council,
    StandIn,
    Nobody,
}

/// Who answered the probe's `initialize`: Council with a result, the bridge's stand-in in its place
/// (`STAND_IN_META`), or nobody with a result.
fn answered_by(stdout: &str) -> Answered {
    let result = stdout.lines().find_map(|line| {
        let answer: serde_json::Value = serde_json::from_str(line.trim()).ok()?;
        answer.get("result").cloned()
    });
    match result {
        Some(result) if result["_meta"][crate::bridge::STAND_IN_META] == true => Answered::StandIn,
        Some(_) => Answered::Council,
        None => Answered::Nobody,
    }
}
