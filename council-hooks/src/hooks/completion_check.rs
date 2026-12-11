//! `completion-check` (end of a turn, injected): the completion checklist mcp-server renders for the
//! files this tree has uncommitted, delivered by holding the end of the turn once a session, as
//! `completion-check.sh` did. In order:
//!
//! 1. only the end of a turn, and not one that straight follows a held one (`Event::held_before`);
//! 2. once a session (`<session>/completion-check`); a session that already had it is held again
//!    only when the part queued for its next tool call is still there — it made no call, and the
//!    queue file still being there is the proof it was not delivered;
//! 3. a git tree with changes that count as work, newest first, at most 20; the project; the key;
//! 4. which project rules this window was handed — the record the rulebook and the prompts left
//!    (`held_rules`), never only that a rulebook went out — posted with the files, then the fetch
//!    within `AI_COUNCIL_COMPLETION_CHECK_WAIT_S` (8 s) and the hook's 19 s;
//! 5. a miss is told (`completion_check_miss`); a delivery is recorded and the turn held. The part
//!    after `<!--AGENT-ONLY-->` is queued for the next tool call where the agent has a wide channel
//!    a drain hands a queue over in — the hold's reason is on the operator's screen in Claude Code;
//!    elsewhere the whole checklist is the reason, since a queue nobody drains loses it — asked,
//!    where the agent cuts a held turn's reason (`Channels::hold`), for that channel
//!    (`completion_check_fit`), and held whole or not at all.
//!
//! What it does not do: hold the turn where the agent's dialect cannot (`Hook::render` answers None);
//! judge what the checklist says (the server does); tell which uncommitted files are this session's.

use std::cmp::Reverse;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime};

use serde_json::{json, Map, Value};

use crate::budget::Budget;
use crate::channel::Channel;
use crate::config::{self, Config};
use crate::event::{Event, Inbound, Moment, Reply};
use crate::hook::{read_stdin, Hook};
use crate::hooks::completion_check_fit::{self as fit, Fitted};
use crate::hooks::completion_check_miss::{self as miss, Checkpoint, Miss};
use crate::http::Http;
use crate::log::HookLog;
use crate::places::Places;
use crate::project::{self, Project};
use crate::reanalysis::digest_of;
use crate::{git, rulebook, state, window};

const NAME: &str = "completion-check";
/// `hook_budget 19`, 1 s under the 20 s the registration gives it.
pub(crate) const BUDGET: Duration = Duration::from_secs(19);
const AGENT_ONLY: &str = "<!--AGENT-ONLY-->";
const MOST_FILES: usize = 20;
/// The dedup of a session-less checkpoint.
const NO_SESSION_DEDUP: Duration = Duration::from_secs(30 * 60);

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => {
            log.input(&payload);
            if let Some(reply) = turn(hook, &log, &event) {
                say(hook, &log, &event, &reply);
            }
        }
        Inbound::Empty => log.step("no payload"),
    }
    log.end(0);
    0
}

/// One end of a turn, as far as it has been read.
struct Turn<'a> {
    hook: &'a Hook<'a>,
    log: &'a HookLog,
    event: &'a Event,
    config: Config,
    places: Places,
    budget: Budget,
}

fn turn(hook: &Hook, log: &HookLog, event: &Event) -> Option<Reply> {
    if event.moment != Moment::TurnEnd {
        log.step("not the end of a turn");
        return None;
    }
    if event.held_before {
        log.step("stop_hook_active — skip to avoid loop");
        return None;
    }
    let program = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let turn = Turn {
        hook,
        log,
        event,
        config: Config::load(hook.env, &config::file_beside(&program)),
        places: Places::resolve(hook.env),
        budget: Budget::from_start(Instant::now(), BUDGET, hook.env),
    };
    let dir = project::hook_dir(hook.env, &event.cwd);
    let marker = match already(&turn, &dir) {
        Already::Held(reply) => return Some(reply),
        Already::Silent => return None,
        Already::No(marker) => marker,
    };
    checkpoint(&turn, &dir, &marker)
}

enum Already {
    Held(Reply),
    Silent,
    No(PathBuf),
}

/// Whether this session — or, without one, this tree in the last 30 minutes — had its checkpoint.
fn already(turn: &Turn, dir: &Path) -> Already {
    let root = &turn.places.state_root;
    let session = &turn.event.session_id;
    if session.is_empty() {
        let bucket = state::session_dir(root, "");
        let _ = fs::create_dir_all(&bucket);
        let name = format!("completion-check-{}", digest_of(&dir.to_string_lossy(), 32));
        let marker = bucket.join(name);
        if fresh(&marker) {
            turn.log.step("dedup skip (30 min, no session id)");
            return Already::Silent;
        }
        return Already::No(marker);
    }
    let Ok(session_dir) = state::ensure_session_dir(root, session) else {
        return Already::Silent;
    };
    let marker = session_dir.join(NAME);
    if !marker.exists() {
        return Already::No(marker);
    }
    rescued(turn).map_or(Already::Silent, Already::Held)
}

fn fresh(marker: &Path) -> bool {
    let modified = fs::metadata(marker).and_then(|m| m.modified());
    modified.is_ok_and(|at| at.elapsed().is_ok_and(|age| age < NO_SESSION_DEDUP))
}

/// The queued part of the checkpoint nobody collected, held on the turn's only channel instead.
fn rescued(turn: &Turn) -> Option<Reply> {
    let root = &turn.places.state_root;
    let queue = window::agent_dir(root, &turn.event.session_id, "")?.join("pending-delivery");
    let pending = queue.join("checkpoint");
    let body = fs::read_to_string(&pending).ok().filter(|b| !b.is_empty());
    let Some(body) = body else {
        turn.log.step("already fired this session");
        return None;
    };
    let _ = fs::remove_file(&pending);
    turn.log
        .step("queued tail was never collected — delivered through reason instead");
    Some(Reply::hold(format!(
        "The remainder of the completion checkpoint was queued for your next tool call, and you \
         made none — so it is delivered here instead. This is the whole rest of it; read it \
         before you finish.\n\n{}",
        body.trim()
    )))
}

/// The fetch and what follows it, for a turn whose checkpoint is due.
fn checkpoint(turn: &Turn, dir: &Path, marker: &Path) -> Option<Reply> {
    git::run(dir, &["rev-parse", "--git-dir"])?;
    let files = newest_changes(dir, &turn.config.exclude);
    if files.is_empty() {
        turn.log.step("no significant changes");
        return None;
    }
    let Some(project) = find_project(turn, dir) else {
        turn.log.step("no project_id");
        return None;
    };
    if turn.config.token.is_none() {
        turn.log.step("no auth token — fail-open");
        return None;
    }
    let about = Checkpoint {
        session: &turn.event.session_id,
        project: &project.id,
        started: Instant::now(),
    };
    let Some(hold) = hold_channel(turn) else {
        return Some(match fetched(turn, &project, &files, None) {
            Ok(checklist) => delivered(turn, &about, marker, &checklist),
            Err(missed) => told(turn, &about, missed),
        });
    };
    Some(fitted(turn, &about, marker, hold, (&project, &files)))
}

/// The channel a held turn's reason is cut past, for an agent with no queue to put the rest in.
fn hold_channel(turn: &Turn) -> Option<Channel> {
    let channels = turn.hook.channels()?;
    channels.wide.map_or(channels.hold, |_| None)
}

/// The checklist asked for the room the agent's channel leaves, held whole or not at all.
fn fitted(
    turn: &Turn,
    about: &Checkpoint,
    marker: &Path,
    hold: Channel,
    ask: (&Project, &[String]),
) -> Reply {
    let (project, files) = ask;
    let wrap = |checklist: &str| reason(checklist, None);
    match fit::within(hold, wrap, |chars| {
        fetched(turn, project, files, Some(chars))
    }) {
        Ok(Fitted::Whole(checklist)) => delivered(turn, about, marker, &checklist),
        Ok(Fitted::TooLarge(size)) => too_large(turn, about, marker, size, hold),
        Err(missed) => told(turn, about, missed),
    }
}

/// A checklist past the channel after the second ask: the turn is held with what to do instead,
/// and the administrator counts it as missed (`curl_rc` `too-large`) — the model did not get it.
fn too_large(turn: &Turn, about: &Checkpoint, marker: &Path, size: u64, hold: Channel) -> Reply {
    turn.log.step(&format!(
        "checklist larger than the agent's channel ({size} of {} {}) — not held cut",
        hold.limit,
        hold.unit_name()
    ));
    miss::send_event(&turn.config, &turn.budget, about, ("missed", "too-large"));
    let _ = fs::write(marker, "");
    Reply::hold(fit::stand_in(size, hold))
}

/// The uncommitted files that count as work, newest first — a session's own edits are the newest
/// thing in the tree; a deleted file has no time and sorts last.
fn newest_changes(dir: &Path, exclude: &str) -> Vec<String> {
    let mut dated: Vec<(u64, String)> = git::changed_files(dir, exclude)
        .into_iter()
        .map(|path| (seconds_of(&dir.join(&path)), path))
        .collect();
    dated.sort_by_key(|(at, path)| Reverse((*at, path.clone())));
    dated
        .into_iter()
        .take(MOST_FILES)
        .map(|(_, path)| path)
        .collect()
}

fn seconds_of(path: &Path) -> u64 {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|at| at.duration_since(SystemTime::UNIX_EPOCH).ok())
        .map_or(0, |d| d.as_secs())
}

fn find_project(turn: &Turn, dir: &Path) -> Option<Project> {
    let http = Http::new(&turn.config);
    let ask = project::Ask {
        env: turn.hook.env,
        config: &turn.config,
        state_root: &turn.places.state_root,
        http: &http,
        budget: &turn.budget,
        log: turn.log,
    };
    project::resolve(&ask, dir)
}

/// The rendered checklist — within `budget` characters where the agent's channel names one — or
/// why it did not come.
fn fetched(
    turn: &Turn,
    project: &Project,
    files: &[String],
    budget: Option<u64>,
) -> Result<String, Miss> {
    let held = held_rules(turn, project);
    let mut body = json!({
        "project": project.id,
        "edited_files": files,
        "window": held.record,
        "rulebook_in_window": held.rulebook,
    });
    if let Some(chars) = budget {
        body["budget_chars"] = json!(chars);
    }
    let endpoint = project::mcp_endpoint(turn.hook.env, &turn.config);
    let url = format!("{endpoint}/hooks/completion-check");
    let answer =
        Http::new(&turn.config).post_json_within(&url, &body.to_string(), &turn.budget, wait(turn));
    match answer {
        Ok(answer) if !(200..400).contains(&answer.status) => Err(Miss::Refused),
        Ok(answer) if answer.body.is_empty() => Err(Miss::Empty),
        Ok(answer) => Ok(answer.body),
        Err(failure) => Err(Miss::of(&failure)),
    }
}

/// What the reader's window holds of the project's rules, as this machine recorded it.
struct Held {
    /// A rulebook reached the window.
    rulebook: bool,
    /// fqn → version the window was handed: the rulebook's record (`<marker>.versions`, with what
    /// prompts brought since), or before a rulebook what the prompts brought (`<marker>.by-prompt`);
    /// null where there is none — a rulebook whose record is gone is then said to be one.
    record: Value,
}

/// The server counts the rules the window holds and shows the rest, so it is told which, never
/// only that a rulebook went out: a rulebook larger than its channel leaves rules out. `Stop` is
/// the main agent's event, so the reader is the main agent.
fn held_rules(turn: &Turn, project: &Project) -> Held {
    let event = turn.event;
    let none = Held {
        rulebook: false,
        record: Value::Null,
    };
    if event.session_id.is_empty() {
        return none;
    }
    let own = window::Transcript {
        path: &event.reader.transcript,
        mark: turn.hook.compaction(),
    };
    let root = &turn.places.state_root;
    let rulebook = rulebook::in_window(root, &event.session_id, "", own, &project.id);
    let Some(marker) = rulebook::marker(root, &event.session_id, "", own, &project.id) else {
        return none;
    };
    let kept = if rulebook { "versions" } else { "by-prompt" };
    let record = record_of(&PathBuf::from(format!("{}.{kept}", marker.display())));
    Held { rulebook, record }
}

/// A record of `fqn<TAB>version` rows as a JSON object; null when it cannot be read.
fn record_of(path: &Path) -> Value {
    let Ok(text) = fs::read_to_string(path) else {
        return Value::Null;
    };
    let rows = text.lines().filter_map(|line| {
        let mut fields = line.split('\t');
        match (fields.next(), fields.next()) {
            (Some(fqn), Some(version)) if !fqn.is_empty() => {
                Some((fqn.to_owned(), Value::String(version.to_owned())))
            }
            _ => None,
        }
    });
    Value::Object(rows.collect::<Map<String, Value>>())
}

fn wait_seconds(turn: &Turn) -> String {
    turn.hook
        .env
        .get("AI_COUNCIL_COMPLETION_CHECK_WAIT_S")
        .unwrap_or("8")
        .to_owned()
}

fn wait(turn: &Turn) -> Duration {
    let seconds: f64 = wait_seconds(turn).parse().unwrap_or(8.0);
    Duration::from_secs_f64(seconds.max(0.0))
}

fn told(turn: &Turn, about: &Checkpoint, missed: Miss) -> Reply {
    turn.log.step(&format!(
        "completion-check endpoint unavailable (rc={}) — fail-open",
        missed.code()
    ));
    miss::send_event(&turn.config, &turn.budget, about, ("missed", missed.code()));
    let why = missed.reason(&wait_seconds(turn));
    // The agent's line waits in the queue a drain hands over; an agent with none would never read
    // it, and the administrator's count of misses is the event above either way.
    if turn.hook.channels().and_then(|c| c.wide).is_some() {
        miss::tell_the_agent(&turn.places.state_root, about.session, &why);
    }
    Reply::said_only(miss::person_line(&why))
}

fn delivered(turn: &Turn, about: &Checkpoint, marker: &Path, checklist: &str) -> Reply {
    turn.log
        .step(&format!("checklist received ({} bytes)", checklist.len()));
    miss::send_event(&turn.config, &turn.budget, about, ("delivered", "0"));
    let _ = fs::write(marker, "");
    let checklist = checklist.trim();
    let queue = queue_for_tail(turn);
    Reply::hold(reason(checklist, queue.as_deref()))
}

/// Where the part meant for the agent alone is queued: the main agent's delivery queue, where the
/// agent has a wide channel a drain hands it over in; None elsewhere.
fn queue_for_tail(turn: &Turn) -> Option<PathBuf> {
    turn.hook.channels()?.wide?;
    let root = &turn.places.state_root;
    let queue = window::agent_dir(root, &turn.event.session_id, "")?.join("pending-delivery");
    fs::create_dir_all(&queue).ok()?;
    Some(queue.join("checkpoint"))
}

/// The hold's reason: the part a person can act on, the size of the queued rest and what to do to
/// read it — or, with nowhere to queue it or no marker, the whole checklist.
fn reason(checklist: &str, queue: Option<&Path>) -> String {
    let lead = "AI Council completion checkpoint (delivered automatically on stop; \
                fires once per session):\n\n";
    let close = "\n\nAddress the unchecked items that apply, then finish your reply.";
    let Some((head, tail)) = checklist.split_once(AGENT_ONLY) else {
        return format!("{lead}{checklist}{close}");
    };
    let (head, tail) = (head.trim(), tail.trim());
    if tail.is_empty() {
        return format!("{lead}{checklist}{close}");
    }
    let queued = queue.is_some_and(|file| {
        let part =
            format!("AI Council completion checkpoint — the part meant for you alone:\n\n{tail}");
        fs::write(file, part).is_ok()
    });
    if !queued {
        let whole = if queue.is_some() {
            checklist.to_owned()
        } else {
            format!("{head}\n\n{tail}")
        };
        return format!("{lead}{whole}{close}");
    }
    format!("{lead}{head}{}{close}", incomplete(tail))
}

fn incomplete(tail: &str) -> String {
    format!(
        "\n\n**This checklist is INCOMPLETE.** The rest of it ({} characters — the rule bodies, the \
         files you edited and the problems standing in them, the closing steps) is waiting off the \
         operator's screen and arrives on your NEXT TOOL CALL. Make one before you answer; end your \
         turn in prose and you will not have read it.",
        thousands(tail.chars().count())
    )
}

/// `{:,}` as Python formats a count.
fn thousands(n: usize) -> String {
    let digits = n.to_string();
    let mut out = String::new();
    for (i, digit) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(digit);
    }
    out
}

/// The answer through the agent's own form on this event, where it has one.
fn say(hook: &Hook, log: &HookLog, event: &Event, reply: &Reply) {
    let Some(answer) = hook.render(&event.name, reply).filter(|a| !a.is_empty()) else {
        return log.step(&format!(
            "no channel to hold the end of the turn on {}",
            event.name
        ));
    };
    log.output(
        reply.hold.as_deref().unwrap_or_default(),
        reply.said.as_deref(),
    );
    let _ = io::stdout().write_all(answer.as_bytes());
}
