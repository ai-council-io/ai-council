//! `council-hooks channel-probe` — how much a PreToolUse permission-decision channel of Claude Code
//! actually DELIVERS (AF-350, `knowledge/decision/ede8d074d0e0428c8e6adb9792b44d4e`). A developer's
//! instrument, not a hook Council installs: the installer registers it nowhere, so no agent's
//! report names it as one it cannot run. To measure, register it by hand in a sandbox's Claude
//! Code settings (PreToolUse, matcher `Bash`, `command` = this program, `args` = `["channel-probe"]`),
//! arm it, start a NEW session, run any tool, read what arrived, disarm:
//!
//! ```text
//! SENTINEL=$(council-hooks channel-probe --sentinel)     # under this environment's state root
//! echo "deny 60000" > "$SENTINEL"                         # or: allow N / systemMessage N
//! rm "$SENTINEL"
//! ```
//!
//! What it does not do: anything at all without that sentinel — it reads its stdin and exits 0;
//! fire twice in one session; catch a SUB-MARKER excision — every marker survives and the chain
//! holds, so undetected loss stays under one interval plus a marker (~1 034 characters).
//!
//! The payload carries a marker every 1 000 characters, and each marker names the one before it
//! (`«AICPROBE MARK 013479 after 012445 of 060000»`): the highest marker that arrived IS the
//! boundary, and a dropped block shows as one marker whose `after` disagrees with the line above.
//! A checksum travelling inside the payload could not witness its delivery — both of its sides
//! come from the sender. The unit is characters, measured (AF-350); offsets count from the start
//! of the delivered text, header included.

use std::fs;

use serde_json::{json, Map, Value};

use crate::adapters;
use crate::env::Env;
use crate::event::Inbound;
use crate::hook::{read_stdin, Hook};
use crate::log::HookLog;
use crate::places::Places;
use crate::state;

const NAME: &str = "channel-probe";
const SENTINEL: &str = "channel-probe";
const FIRED: &str = "channel-probe-fired";
const STEP: usize = 1000;

/// Real rulebook prose, so nobody can argue the corpus was synthetic.
const SEED: &str = "A verification must be performed on an input, a state, or through an instrument \
that gives the WRONG version a chance to answer wrongly. If the setup removes the condition being \
checked, the check proves nothing and reports success. Every sample carries a positive control: at \
least one row whose correct answer is known before the run. Unanimity across a sample is a symptom of \
a broken instrument far more often than of a broken subject. ";

pub fn run(env: &Env, args: &[String]) -> i32 {
    if args.first().map(String::as_str) == Some("--sentinel") {
        println!(
            "{}",
            Places::resolve(env).state_root.join(SENTINEL).display()
        );
        return 0;
    }
    let log = HookLog::start(NAME, env);
    let payload = read_stdin();
    let (session, event) = match read(env, &payload) {
        Ok(read) => read,
        Err(step) => {
            log.step(&step);
            log.end(0);
            return 0;
        }
    };
    if let Some(shot) = armed(env, &log, &session) {
        let event = if event.is_empty() {
            "PreToolUse".to_owned()
        } else {
            event
        };
        println!("{}", envelope(&event, &shot));
    }
    log.end(0);
    0
}

/// The session and the event, as Claude Code's payload names them; the line to log when another
/// agent's payload came under this registration.
fn read(env: &Env, payload: &str) -> Result<(String, String), String> {
    let (agent, dialect) = adapters::for_agent("claude-code").map_err(|why| why.clone())?;
    let hook = Hook::new(env, agent, dialect);
    match hook.read(payload) {
        Inbound::StepAside(caller) => Err(hook.step_aside_line(&caller)),
        Inbound::Event(event) => Ok((event.session_id, event.name)),
        Inbound::Empty => Ok((String::new(), String::new())),
    }
}

/// What the sentinel asks for — once per session — or None.
fn armed(env: &Env, log: &HookLog, session: &str) -> Option<Shot> {
    let root = Places::resolve(env).state_root;
    let text = fs::read_to_string(root.join(SENTINEL)).ok()?;
    let mut words = text.lines().next().unwrap_or("").split_whitespace();
    let (mode, size) = (words.next().unwrap_or(""), words.next().unwrap_or(""));
    if !matches!(mode, "allow" | "deny" | "systemMessage") {
        log.step(&format!("channel-probe: bad mode '{mode}' — doing nothing"));
        return None;
    }
    let Some(size) = size
        .bytes()
        .all(|b| b.is_ascii_digit())
        .then(|| size.parse::<usize>().ok())
        .flatten()
    else {
        log.step(&format!("channel-probe: bad size '{size}' — doing nothing"));
        return None;
    };
    if !session.is_empty() {
        let fired = state::ensure_session_dir(&root, session).ok()?.join(FIRED);
        if fired.exists() {
            return None;
        }
        let _ = fs::write(fired, "");
    }
    Some(Shot {
        mode: mode.to_owned(),
        size,
    })
}

struct Shot {
    mode: String,
    size: usize,
}

/// The three documented shapes: a refusal or a permission carrying the reason, or a system message
/// in both of the places it is documented, so a client reading either finds it.
fn envelope(event: &str, shot: &Shot) -> Value {
    let text = body(shot);
    let mut specific = Map::new();
    specific.insert("hookEventName".to_owned(), json!(event));
    let mut out = Map::new();
    if shot.mode == "systemMessage" {
        specific.insert("systemMessage".to_owned(), json!(text));
        out.insert("systemMessage".to_owned(), json!(text));
    } else {
        specific.insert("permissionDecision".to_owned(), json!(shot.mode));
        specific.insert("permissionDecisionReason".to_owned(), json!(text));
    }
    out.insert("hookSpecificOutput".to_owned(), Value::Object(specific));
    Value::Object(out)
}

/// `size` characters: BEGIN, markers every STEP characters of SEED prose, END.
fn body(shot: &Shot) -> String {
    let (mode, size) = (&shot.mode, shot.size);
    let begin = format!("AICPROBE BEGIN mode={mode} size={size}\n");
    let end = format!("\nAICPROBE END mode={mode} size={size}\n");
    let end_len = end.chars().count();
    let budget = size.saturating_sub(end_len);
    let mut out = begin.clone();
    let mut total = begin.chars().count();
    let mut prev = "------".to_owned();
    while total < budget {
        let mark = format!("\n\u{ab}AICPROBE MARK {total:06} after {prev} of {size:06}\u{bb}\n");
        prev = format!("{total:06}");
        total += mark.chars().count();
        out.push_str(&mark);
        let target = total + STEP;
        while total < target && total < budget {
            let chunk = (target.min(budget) - total).min(SEED.len());
            out.push_str(&SEED[..chunk]);
            total += chunk;
        }
    }
    // Python's `[:budget]` with a budget below zero keeps all but its last few characters.
    let keep = if size >= end_len {
        budget
    } else {
        begin.chars().count().saturating_sub(end_len - size)
    };
    let mut text: String = out.chars().take(keep).collect();
    text.push_str(&end);
    text
}
