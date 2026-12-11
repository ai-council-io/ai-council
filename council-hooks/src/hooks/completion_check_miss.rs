//! What `completion-check` says about a checkpoint: the `completion_checkpoint` event for both
//! outcomes (an administrator's count of misses needs a denominator), and, for a miss, one line in
//! the main agent's delivery queue once a session and one line for the person every time.
//!
//! The event is sent inline, not filed in the hook-event outbox: that outbox is drained on the next
//! TOOL CALL, and the end of a turn is exactly the moment there may never be another one. Its body
//! carries the two ids, stripped to what a quote-free JSON value can hold, and nothing else of the
//! project (the `client_hook_event` contract, AM-2.2).
//!
//! What it does not do: hold the turn on a miss — a server that cannot answer must not hold a
//! person's turn.

use std::fs;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::json;

use crate::budget::Budget;
use crate::config::Config;
use crate::http::{Failure, Http};
use crate::window;

/// The persisted name of the event — `ai_council_shared.hook_events` holds the definition.
pub const EVENT_TYPE: &str = "completion_checkpoint";
const EVENT_CAP: Duration = Duration::from_secs(1);

/// Why a checkpoint was not fetched, as the transfer ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Miss {
    /// The hook had no time left to ask at all.
    Budget,
    TimedOut,
    Unresolved,
    Unreached,
    /// The server answered with an error status.
    Refused,
    /// The server answered with an empty body.
    Empty,
    Failed,
}

impl Miss {
    /// The miss a failed transfer was.
    pub fn of(failure: &Failure) -> Self {
        let words = match failure {
            Failure::NoTimeLeft => return Self::Budget,
            Failure::Unreached(words) | Failure::Transport(words) => words.to_lowercase(),
        };
        if words.contains("timed out") || words.contains("timeout") {
            Self::TimedOut
        } else if words.contains("resolve") || words.contains("dns") {
            Self::Unresolved
        } else if matches!(failure, Failure::Unreached(_)) {
            Self::Unreached
        } else {
            Self::Failed
        }
    }

    /// The transfer's exit code as `curl` gave it, for the event; a budget miss counts as 28, as it
    /// always did, so the administrator's count is unchanged.
    pub fn code(self) -> &'static str {
        match self {
            Self::Budget | Self::TimedOut => "28",
            Self::Unresolved => "6",
            Self::Unreached => "7",
            Self::Refused => "22",
            Self::Empty => "0",
            Self::Failed => "56",
        }
    }

    /// The cause in words a person can act on.
    pub fn reason(self, wait_s: &str) -> String {
        match self {
            Self::TimedOut => format!("the server did not answer within {wait_s} s"),
            Self::Budget => "this hook had no time left to ask the server".to_owned(),
            Self::Unresolved => "the server's address could not be resolved".to_owned(),
            Self::Unreached => "the server could not be reached".to_owned(),
            Self::Refused => "the server answered with an error".to_owned(),
            Self::Empty => "the server answered with nothing".to_owned(),
            Self::Failed => "the request to the server failed".to_owned(),
        }
    }
}

/// What the event is about: the session, the project, when the fetch began.
pub struct Checkpoint<'a> {
    pub session: &'a str,
    pub project: &'a str,
    pub started: Instant,
}

/// The `completion_checkpoint` event, one bounded POST, its answer ignored.
pub fn send_event(config: &Config, budget: &Budget, about: &Checkpoint, outcome: (&str, &str)) {
    let (sid, pid) = (plain(about.session), plain(about.project));
    if sid.is_empty() || pid.is_empty() || config.token.is_none() {
        return;
    }
    let (outcome, code) = outcome;
    let body = json!({
        "session_id": sid,
        "event_type": EVENT_TYPE,
        "occurred_at_ms": now_ms(),
        "payload": {
            "project_id": pid,
            "outcome": outcome,
            "waited_ms": about.started.elapsed().as_millis().to_string(),
            "curl_rc": code,
        },
    });
    let url = format!("{}/api/v1/telemetry/hook-events", config.api_url);
    let _ = Http::new(config).post_json_within(&url, &body.to_string(), budget, EVENT_CAP);
}

/// The agent's line, once a session: queued for the next tool call of the main agent.
pub fn tell_the_agent(root: &std::path::Path, session: &str, why: &str) {
    if session.is_empty() {
        return;
    }
    let Some(dir) = window::agent_dir(root, session, "") else {
        return;
    };
    let told = dir.join("completion-check-miss-told");
    let queue = dir.join("pending-delivery");
    if told.exists() || fs::create_dir_all(&queue).is_err() {
        return;
    }
    let line = format!(
        "AI Council: the completion checkpoint could not be fetched this turn — {why}. Nothing was\n\
         withheld from you deliberately, and nothing is blocked. If you are finishing work, call\n\
         `think_about_whether_you_are_done` to get the checklist yourself.\n"
    );
    if fs::write(queue.join("checkpoint-missed"), line).is_ok() {
        let _ = fs::write(told, "");
    }
}

/// The person's line, every miss: a person is watching THIS turn end.
pub fn person_line(why: &str) -> String {
    format!(
        "AI Council: completion checkpoint not delivered — {why}. Nothing is blocked; the next end of a turn tries again."
    )
}

fn plain(id: &str) -> String {
    id.chars()
        .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'))
        .collect()
}

fn now_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_millis())
}
